"""Connect Redshift to Aurora, to another warehouse and to Lambda: make demo P=07"""

import json
from pathlib import Path

import boto3
import integrations as ig
from botocore.exceptions import ClientError

from labs_common import aurora
from labs_common import store as store_module
from labs_common.aurora import Database, sql_state
from labs_common.checks import expect, terraform_outputs, wait_until
from labs_common.redshift import QueryError, Redshift, Result

REGION = "us-east-1"
USD_PER_RPU_HOUR = 0.375
PERMISSION_DENIED = "42501"  # https://www.postgresql.org/docs/17/errcodes-appendix.html
NO_SCRAM = "authentication method 10"  # what a PostgreSQL client says that does not know SCRAM


def failure(action) -> QueryError | None:
    """Run some SQL that should fail and return the error."""
    try:
        action()
    except QueryError as error:
        return error
    return None


def first_line(error: QueryError) -> str:
    return str(error).splitlines()[0]


def fresh(db: Redshift, sql: str) -> Result:
    """Run a query without the result cache, so that an old answer cannot pass for a live one."""
    return db.run_all(["set enable_result_cache_for_session to off", sql])[1]


def settled(db: Redshift, sql: str) -> list[dict]:
    """Read a system view. Its rows arrive late, so wait until two answers are the same."""
    seen: list[list[dict]] = [[]]

    def complete() -> bool:
        seen.append(db.run(sql).rows)
        found = any(value is not None for row in seen[-1] for value in row.values())
        return found and seen[-1] == seen[-2]

    wait_until(complete, "the system view", interval=2)
    return seen[-1]


# Before the first query


def check_guards(warehouses: dict[str, dict]) -> None:
    api = boto3.client("redshift-serverless", region_name=REGION)
    for name, warehouse in warehouses.items():
        group = api.get_workgroup(workgroupName=warehouse["workgroup"])["workgroup"]
        settings = {p["parameterKey"]: p["parameterValue"] for p in group["configParameters"]}
        limits = api.list_usage_limits(resourceArn=group["workgroupArn"])["usageLimits"]
        expect(
            (group["baseCapacity"], group["maxCapacity"]) == (4, 4)
            and settings["max_query_execution_time"] == "300"
            and [(x["usageType"], x["amount"], x["breachAction"]) for x in limits]
            == [("serverless-compute", 2, "deactivate")],
            f"the {name} stays at 4 RPU, with limits of 5 minutes a query and 2 RPU-hours",
        )
        expect(not group["publiclyAccessible"], f"the {name} is not reachable from the internet")


def check_network(vpc_id: str, groups: dict[str, str]) -> None:
    ec2 = boto3.client("ec2", region_name=REGION)
    rules = ec2.describe_security_group_rules(
        Filters=[{"Name": "group-id", "Values": [groups["database"]]}]
    )["SecurityGroupRules"]
    allowed = [
        (r["IsEgress"], r["IpProtocol"], r["FromPort"], r["ToPort"])
        + (r.get("ReferencedGroupInfo", {}).get("GroupId"),)
        for r in rules
    ]
    expect(
        allowed == [(False, "tcp", 5432, 5432, groups["warehouse"])],
        "Aurora accepts one thing: port 5432 from the security group of the producer",
    )
    internet = ec2.describe_internet_gateways(
        Filters=[{"Name": "attachment.vpc-id", "Values": [vpc_id]}]
    )["InternetGateways"]
    nat = ec2.describe_nat_gateways(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}])["NatGateways"]
    expect(not internet and not nat, "the network has no internet gateway and no NAT gateway")


def connect(warehouse: dict[str, str], name: str) -> Redshift:
    db = Redshift(warehouse["workgroup"], warehouse["database"], warehouse["secret_arn"], REGION)

    def answers() -> bool:
        try:
            return db.run("select 1 as one").value() == 1
        except (QueryError, ClientError) as error:
            print(f"not ready yet: {error}")
            return False

    wait_until(answers, f"the first answer from the {name}", timeout=180, interval=10)
    return db


# Federated query


def reset(producer: Redshift, consumer: Redshift) -> None:
    """Remove what an earlier run left behind. These statements have no IF EXISTS."""
    if consumer.run(
        "select 1 from svv_redshift_databases where database_name = :name", name=ig.SHARED_DB
    ).rows:
        consumer.run(f"drop database {ig.SHARED_DB}")
    if producer.run(
        "select 1 from svv_datashares where share_name = :name and share_type = 'OUTBOUND'",
        name=ig.SHARE,
    ).rows:
        producer.run(f"drop datashare {ig.SHARE}")


def load_sales(producer: Redshift, store, customers) -> None:
    producer.run_all(ig.CREATE_SALES)
    for statement in ig.inserts("sales.customers", customers.drop(columns="masked")):
        producer.run(statement)
    for statement in ig.inserts("sales.order_items", ig.items(store)):
        producer.run(statement)


def open_live_schema(admin: Database, producer: Redshift, out: dict, role: str) -> None:
    """Create the user in Aurora and the external schema in Redshift."""
    secrets = boto3.client("secretsmanager", region_name=REGION)
    secret = out["reader_secret_arn"]
    password = json.loads(secrets.get_secret_value(SecretId=secret)["SecretString"])["password"]
    ig.set_reader(admin, password, "scram-sha-256")

    # The same secret through the RDS Data API. If this works and Redshift fails, the password is
    # fine and the network, the role or the sign-in method is not.
    reader = aurora.connect(out["cluster_arn"], secret, out["database"], REGION)
    count = reader.run("SELECT count(*) AS n FROM products")[0]["n"]
    state = sql_state(lambda: reader.run("UPDATE products SET stock = 0"))
    expect(
        count > 0 and state == PERMISSION_DENIED,
        f"the user for Redshift reads {count} products in Aurora and may not change them",
    )

    def attempt() -> QueryError | None:
        def create_and_read() -> None:
            for statement in ig.live_schema(out["host"], out["database"], role, secret):
                producer.run(statement)
            producer.run("select count(*) from live.products")

        return failure(create_and_read)

    error, method = attempt(), "SCRAM"
    if error is not None and NO_SCRAM in str(error).lower():
        # Federated queries did not know SCRAM, the default of PostgreSQL, in our run (see README).
        # MD5 is weaker, but here it only protects a random password inside TLS.
        print(f"    Redshift says: {first_line(error)}")
        ig.set_reader(admin, password, "md5")
        error, method = attempt(), "MD5"
    if error is not None:
        raise error
    expect(True, f"Redshift signs in to Aurora with a secret, and the password check is {method}")
    # Aurora hides rds.force_ssl from SQL, but shows its effect: which connections it accepts.
    rules = admin.run(
        "SELECT type FROM pg_hba_file_rules WHERE type LIKE 'host%'"
        " AND 'all' = ANY(database) AND 'all' = ANY(user_name)"
    )
    expect(
        [rule["type"] for rule in rules] == ["hostssl"],
        "Aurora refuses connections without TLS, so this one is encrypted",
    )


def check_federated(producer: Redshift, store) -> None:
    totals = {row["category"]: row["cents"] for row in fresh(producer, ig.LIVE_JOIN).rows}
    expect(
        totals == ig.cents_by_category(store),
        "sales in Redshift join with products in Aurora, and every total is right",
    )

    category = store.products["category"].iloc[0]
    wanted = int((store.products["category"] == category).sum())
    sql = ig.one_category(category)
    print("    " + producer.explain(sql).replace("\n", "\n    "))
    result = fresh(producer, sql)
    remote = settled(producer, ig.REMOTE_QUERIES.format(query_id=result.query_id))
    for query in remote:
        print(f"    Redshift asked Aurora: {query['sql']}")
    expect(
        len(result.rows) == wanted < len(store.products)
        and sum(query["received"] or 0 for query in remote) == wanted
        and all("where" in query["sql"].lower() for query in remote),
        f"the filter ran in Aurora: {wanted} of {len(store.products)} products crossed the network",
    )


def check_live(admin: Database, producer: Redshift, store) -> None:
    def prices(table: str) -> dict[int, int]:
        rows = fresh(producer, ig.PRODUCTS.format(table=table)).rows
        return {row["product_id"]: row["price_cents"] for row in rows}

    producer.run("drop table if exists products_copy")
    producer.run("create table products_copy as select * from live.products")
    before = prices("live.products")
    expect(
        before == prices("products_copy") and len(before) == len(store.products),
        "a copy of the products in Redshift starts out the same as the live table",
    )
    new = max(before) + 1
    admin.run("UPDATE products SET price_cents = price_cents + 1000 WHERE product_id = 1")
    admin.run("INSERT INTO products VALUES (:id, 'NEW-1', 'books', 500, 1)", id=new)
    expect(
        prices("live.products") == before | {1: before[1] + 1000, new: 500},
        "a changed price and a new product in Aurora are visible in the next query, without a load",
    )
    expect(prices("products_copy") == before, "the copy still has the old products")

    error = failure(lambda: producer.run("insert into live.products values (0, 'X', 'x', 1, 1)"))
    count = admin.run("SELECT count(*) AS n FROM products")[0]["n"]
    expect(
        error is not None and count == new,
        f"Redshift cannot write to Aurora: {error and first_line(error)}",
    )


# Data sharing


def check_sharing(producer: Redshift, consumer: Redshift, warehouses: dict, store) -> None:
    source, target = warehouses["producer"]["namespace_id"], warehouses["consumer"]["namespace_id"]
    for statement in ig.share(target):
        producer.run(statement)  # one by one: this GRANT is refused in a transaction
    wait_until(
        lambda: (
            consumer.run(
                "select 1 from svv_datashares where share_name = :name and share_type = 'INBOUND'",
                name=ig.SHARE,
            ).rows
        ),
        "the datashare to arrive",
    )
    consumer.run(ig.open_share(source))

    shared = f"{ig.SHARED_DB}.sales.order_items"

    def totals(db: Redshift, table: str) -> dict[str, int]:
        return fresh(db, ig.ITEM_TOTALS.format(table=table)).rows[0]

    items = store.order_items
    truth = {
        "items": len(items),
        "cents": int((items["quantity"] * items["unit_price_cents"]).sum()),
    }
    own = consumer.run("select count(*) from svv_table_info").value()
    expect(
        totals(consumer, shared) == truth and own == 0,
        f"the consumer reads {truth['items']:,} shared rows and has no table of its own",
    )

    producer.run("insert into sales.order_items values (0, 1, 2, 5000)")
    truth = {"items": truth["items"] + 1, "cents": truth["cents"] + 10_000}
    expect(
        totals(consumer, shared) == truth,
        "a new row of the producer is in the consumer's next query",
    )
    error = failure(lambda: consumer.run(f"insert into {shared} values (0, 1, 2, 5000)"))
    expect(
        error is not None and totals(producer, "sales.order_items") == truth,
        f"the same INSERT is refused on the consumer: {error and first_line(error)}",
    )


def check_revoke(producer: Redshift, consumer: Redshift, namespace: str) -> None:
    query = f"select count(*) from {ig.SHARED_DB}.sales.order_items"
    expect(fresh(consumer, query).value() > 0, "before REVOKE the consumer can still read")
    producer.run(ig.unshare(namespace))
    error = wait_until(lambda: failure(lambda: fresh(consumer, query)), "the revoke to take effect")
    expect(True, f"after REVOKE the same query is refused: {first_line(error)}")
    rows = producer.run("select count(*) from sales.order_items").value()
    expect(rows > 0, "the producer still has its data")


# Lambda UDF


def check_lambda(consumer: Redshift, role: str, function: dict[str, str], customers) -> None:
    def create(name: str, types: str = "varchar", options: str = "") -> None:
        consumer.run(ig.lambda_function(name, types, function["name"], role, options))

    create("f_mask_email")
    create("f_mask_email_small", options=f"max_batch_rows {ig.BATCH_ROWS}")

    truth = dict(zip(customers["customer_id"], customers["masked"], strict=True))
    results = {}
    for name in ("f_mask_email", "f_mask_email_small"):
        results[name] = fresh(consumer, ig.mask_customers(name))
        found = {row["customer_id"]: row["masked"] for row in results[name].rows}
        expect(found == truth, f"{name} masks {len(truth)} addresses, each in the right row")
    missing = [i for i, masked in truth.items() if masked is None]
    expect(
        len(missing) == len(ig.NO_EMAIL),
        f"a missing address (NULL) stays NULL, for {len(missing)} customers",
    )

    calls = {}
    for name, result in results.items():
        row = settled(consumer, ig.LAMBDA_CALLS.format(query_id=result.query_id))[0]
        print(f"    {name}: {row['sent']} rows in {row['calls']} calls")
        calls[name] = row["calls"]
    few, many = calls["f_mask_email"], calls["f_mask_email_small"]
    expect(
        few < many < len(truth) and many >= len(truth) / ig.BATCH_ROWS,
        f"rows travel in batches: {few} calls of Lambda for {len(truth)} rows,"
        f" and {many} with at most {ig.BATCH_ROWS} rows in each",
    )

    table = f"{ig.SHARED_DB}.sales.customers"
    error = failure(lambda: consumer.run(f"select f_mask_email(country) from {table}"))
    expect(
        error is not None and "not an email address" in str(error),
        f"an error that the function reports fails the query: {error and first_line(error)}",
    )

    # The same Lambda function, wrongly declared with two arguments, which makes it crash.
    create("f_mask_email", types="varchar, varchar")
    error = failure(lambda: consumer.run(f"select f_mask_email(email, country) from {table}"))
    expect(
        error is not None and "not an email address" not in str(error),
        f"a crash of the function fails the query too: {error and first_line(error)}",
    )
    logs = boto3.client("logs", region_name=REGION)
    wait_until(
        lambda: logs.filter_log_events(
            logGroupName=function["log_group"], filterPattern='"too many values to unpack"'
        )["events"],
        "the crash in the log of the function",
    )
    expect(True, "the reason of the crash is in the function's log group")


def print_cost(warehouses: dict[str, Redshift]) -> None:
    for name, db in warehouses.items():
        seconds = db.charged_rpu_seconds()
        print(
            f"    {name}: {seconds:,} RPU-seconds charged so far,"
            f" about ${seconds / 3600 * USD_PER_RPU_HOUR:.2f} (the last minutes can be missing)"
        )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    warehouses, cluster = out["warehouses"], out["aurora"]
    check_guards(warehouses)
    check_network(out["vpc_id"], out["security_groups"])

    # Prepare Aurora first, because Redshift is billed for every second it is awake.
    store = store_module.generate(orders=2_000)
    customers = ig.customers(store)
    admin = aurora.connect(
        cluster["cluster_arn"], cluster["admin_secret_arn"], cluster["database"], REGION
    )
    admin.wait_until_ready()
    ig.create_products(admin, store)

    producer = connect(warehouses["producer"], "producer")
    consumer = connect(warehouses["consumer"], "consumer")
    reset(producer, consumer)
    load_sales(producer, store, customers)

    open_live_schema(admin, producer, cluster, warehouses["producer"]["role_arn"])
    check_federated(producer, store)
    check_live(admin, producer, store)

    check_sharing(producer, consumer, warehouses, store)
    check_lambda(consumer, warehouses["consumer"]["role_arn"], out["lambda"], customers)
    check_revoke(producer, consumer, warehouses["consumer"]["namespace_id"])

    print_cost({"producer": producer, "consumer": consumer})
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
