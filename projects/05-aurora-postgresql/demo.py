"""Run the shop on real Aurora PostgreSQL: make demo P=05"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

import aurora_shop as shop
import boto3
import numpy as np
from product_vectors import embeddings, nearest, to_literal

from labs_common import aurora
from labs_common import store as store_module
from labs_common.aurora import Database, sql_state
from labs_common.checks import expect, terraform_outputs, wait_until
from labs_common.store import Store

REGION = "us-east-1"
CUSTOMER = 2  # an ordinary customer; number 1 is the wholesale customer
PRODUCT = 1
NEW_ORDER = 900_001

# SQLSTATE codes: https://www.postgresql.org/docs/17/errcodes-appendix.html
CHECK_VIOLATION = "23514"
FOREIGN_KEY_VIOLATION = "23503"
UNIQUE_VIOLATION = "23505"
LOCK_NOT_AVAILABLE = "55P03"


def check_setup(out: dict[str, str]) -> None:
    """Configuration only: what AWS has stored."""
    rds = boto3.client("rds", region_name=REGION)
    ec2 = boto3.client("ec2", region_name=REGION)
    cluster = rds.describe_db_clusters(DBClusterIdentifier=out["cluster_id"])["DBClusters"][0]
    instance = rds.describe_db_instances(DBInstanceIdentifier=out["instance_id"])["DBInstances"][0]
    scaling = cluster["ServerlessV2ScalingConfiguration"]
    expect(
        (scaling["MinCapacity"], scaling["MaxCapacity"]) == (0, 1),
        f"capacity is 0 to 1 ACU, and it pauses after {scaling['SecondsUntilAutoPause']} idle "
        "seconds (configuration only, not waited for)",
    )
    groups = [group["VpcSecurityGroupId"] for group in cluster["VpcSecurityGroups"]]
    rules = [
        rule
        for group in ec2.describe_security_groups(GroupIds=groups)["SecurityGroups"]
        for rule in group["IpPermissions"]
    ]
    gateways = ec2.describe_internet_gateways(
        Filters=[{"Name": "attachment.vpc-id", "Values": [out["vpc_id"]]}]
    )["InternetGateways"]
    expect(
        len(groups) > 0 and not rules and not gateways and not instance["PubliclyAccessible"],
        "the database has no public address, no inbound rules and no internet gateway",
    )
    expect(
        cluster["StorageEncrypted"] and cluster["MasterUserSecret"]["SecretArn"] is not None,
        "storage is encrypted, and RDS keeps the password in Secrets Manager",
    )


def check_load(db: Database, store: Store) -> None:
    rows = shop.load(db, store)
    print(f"loaded {rows:,} rows")
    totals = db.run("SELECT count(*) AS orders, sum(total_cents) AS cents FROM orders")[0]
    expect(
        (totals["orders"], totals["cents"]) == (len(store.orders), store.orders.total_cents.sum()),
        "the number of orders and their total are the same in Aurora as in the source",
    )


def check_index(db: Database, store: Store) -> None:
    query = shop.ORDERS_OF_CUSTOMER
    mine = store.orders[store.orders.customer_id == CUSTOMER]
    expect(len(mine) > 0, f"customer {CUSTOMER} has {len(mine)} of {len(store.orders):,} orders")

    def orders_found() -> list[int]:
        return sorted(row["order_id"] for row in db.run(query, customer=CUSTOMER))

    before = shop.explain(db, query, customer=CUSTOMER)
    found_before = orders_found()
    expect(
        shop.scanned_tables(before) == {"orders"} and not shop.used_indexes(before),
        "without an index, PostgreSQL plans to read the whole table",
    )
    db.run("CREATE INDEX orders_by_customer ON orders (customer_id)")
    db.run("ANALYZE orders")
    after = shop.explain(db, query, customer=CUSTOMER)
    found_after = orders_found()
    expect(
        shop.used_indexes(after) == {"orders_by_customer"} and not shop.scanned_tables(after),
        "with the index, the same query plans to use it and no longer scans",
    )
    expect(
        found_before == found_after == list(mine.order_id),
        "both ways return the same orders",
    )


def check_transactions(db: Database) -> None:
    stock = shop.stock_of(db, PRODUCT)

    def sell(order_id: int, quantity: int, customer: int = CUSTOMER) -> None:
        with db.transaction() as tx:
            shop.add_order(tx, order_id, customer, PRODUCT, quantity)
            expect(
                shop.order_exists(tx, order_id) and not shop.order_exists(db, order_id),
                f"order {order_id} exists inside its transaction, and nobody else sees it yet",
            )
            shop.take_stock(tx, PRODUCT, quantity)

    # First prove that a sale works, so the refusals below mean something.
    sell(NEW_ORDER, 3)
    expect(
        shop.order_exists(db, NEW_ORDER) and shop.stock_of(db, PRODUCT) == stock - 3,
        "after the commit, the order is there and the stock is 3 lower",
    )
    state = sql_state(lambda: sell(NEW_ORDER + 1, stock))
    expect(state == CHECK_VIOLATION, "selling more than the stock breaks a CHECK constraint")
    items = db.run("SELECT order_item_id FROM order_items WHERE order_id = :id", id=NEW_ORDER + 1)
    expect(
        not shop.order_exists(db, NEW_ORDER + 1)
        and not items
        and shop.stock_of(db, PRODUCT) == stock - 3,
        "the failed sale left nothing: no order, no item, the same stock",
    )

    def add(order_id: int, customer: int) -> str | None:
        return sql_state(lambda: shop.add_order(db, order_id, customer, PRODUCT, 1))

    expect(
        add(NEW_ORDER + 2, 999_999) == FOREIGN_KEY_VIOLATION,
        "a foreign key refuses an order of an unknown customer",
    )
    expect(add(NEW_ORDER, CUSTOMER) == UNIQUE_VIOLATION, "a primary key refuses a second copy")


def check_locks(db: Database) -> None:
    def try_lock(mode: str) -> str | None:
        def lock() -> None:
            with db.transaction() as tx:
                shop.lock_product(tx, PRODUCT, mode)

        return sql_state(lock)

    def update_with_timeout() -> None:
        with db.transaction() as tx:
            shop.set_local(tx, "lock_timeout", "2s")
            shop.take_stock(tx, PRODUCT, 1)

    expect(
        try_lock("UPDATE") is None and sql_state(update_with_timeout) is None,
        "a free row can be locked and updated",
    )
    with db.transaction() as reader:
        shop.lock_product(reader, PRODUCT, "SHARE")
        expect(
            try_lock("SHARE") is None and try_lock("UPDATE") == LOCK_NOT_AVAILABLE,
            "two transactions can share a lock, but FOR UPDATE is refused meanwhile",
        )

    stock = shop.stock_of(db, PRODUCT)
    sessions = Queue()

    def wait_and_update() -> None:
        with db.transaction() as tx:
            sessions.put(shop.session_id(tx))
            shop.take_stock(tx, PRODUCT, 1)

    # The holder is the inner block, so on any failure it lets go before the pool is waited for.
    with ThreadPoolExecutor(1) as pool, db.transaction() as holder:
        holding = shop.session_id(holder)
        shop.take_stock(holder, PRODUCT, 1)  # locks the row until the transaction ends
        expect(
            try_lock("UPDATE") == LOCK_NOT_AVAILABLE,
            "while one transaction holds the row, FOR UPDATE NOWAIT is refused at once",
        )
        expect(
            sql_state(update_with_timeout) == LOCK_NOT_AVAILABLE,
            "an UPDATE gives up when lock_timeout has passed",
        )
        expect(
            shop.stock_of(holder, PRODUCT) == stock - 1 and shop.stock_of(db, PRODUCT) == stock,
            "a plain SELECT is not blocked, and reads the last committed value",
        )
        second = pool.submit(wait_and_update)
        waiting = sessions.get(timeout=60)
        # Must stay below the 45 seconds after which the Data API cancels the waiting UPDATE.
        wait_until(
            lambda: shop.is_blocked_by(db, waiting, holding),
            "the second UPDATE to be blocked",
            timeout=25,
            interval=0.5,
        )
        expect(not second.done(), "without a timeout, a second UPDATE waits for the first")
    second.result(timeout=60)
    expect(
        shop.stock_of(db, PRODUCT) == stock - 2,
        "it continued after the commit, and both updates counted",
    )


def check_vectors(db: Database, store: Store) -> None:
    products = store.products
    vectors = embeddings(products)
    query = vectors[PRODUCT - 1]
    category = products.category[PRODUCT - 1]
    other = least_similar_category(vectors, products, query)
    search = {
        "product_id": PRODUCT,
        "query": to_literal(query),
        "max_price": 15_000,
        "how_many": 5,
    }
    allowed = ((products.price_cents < 15_000) & (products.product_id != PRODUCT)).to_numpy()
    truth = nearest(vectors, query, 5, allowed)

    def ids(rows: list[dict]) -> list[int]:
        return [row["product_id"] for row in rows]

    with db.transaction() as tx:
        exact, indexes = shop.similar(tx, use_index=False, **search)
    expect(
        ids(exact) == truth and not indexes,
        "the 5 most similar products under $150 are the same as calculated in Python",
    )
    expect(
        {row["category"] for row in exact} == {category}, f"all 5 are {category}, like the query"
    )

    db.run("CREATE INDEX products_by_meaning ON products USING hnsw (embedding vector_cosine_ops)")
    with db.transaction() as tx:
        close, indexes = shop.similar(tx, use_index=True, **search)
    found = len(set(ids(close)) & set(truth))
    expect(
        indexes == {"products_by_meaning"} and found >= 4,
        f"the HNSW index found {found} of these 5 (it is approximate, so 4 would do)",
    )

    # The index hands over its nearest candidates first, and only then SQL filters them.
    def search_other(iterative: str) -> list[dict]:
        with db.transaction() as tx:
            shop.set_local(tx, "hnsw.ef_search", "10")
            shop.set_local(tx, "hnsw.iterative_scan", iterative)
            rows, used = shop.similar(tx, use_index=True, category=other, **search)
        expect(used == {"products_by_meaning"}, f"iterative_scan = {iterative}: uses the index")
        return rows

    few = search_other("off")
    enough = search_other("strict_order")
    expect(
        len(few) < 5 and len(enough) == 5 and {row["category"] for row in enough} == {other},
        f"asking for 5 {other} products near a {category} product returned {len(few)}, "
        "and all 5 with iterative scans",
    )


def least_similar_category(vectors: np.ndarray, products, query: np.ndarray) -> str:
    """The category whose products are the least similar to the query on average."""
    similarity = products.assign(similarity=vectors @ query).groupby("category").similarity.mean()
    return similarity.idxmin()


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    store = store_module.generate(orders=10_000)
    db = aurora.connect(out["cluster_arn"], out["secret_arn"], out["database_name"], REGION)

    check_setup(out)
    db.wait_until_ready()
    check_load(db, store)
    check_index(db, store)
    check_transactions(db)
    check_locks(db)
    check_vectors(db, store)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
