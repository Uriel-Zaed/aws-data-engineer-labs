"""Run the order store on real DynamoDB: make demo P=04"""

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3
import order_store as shop
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from capacity import read_units, write_units

from labs_common import store as store_module
from labs_common.aws import assume_role
from labs_common.checks import error_code, expect, terraform_outputs, wait_until

REGION = "us-east-1"
SHOPPER, STRANGER = "C1", "C2"
PUBLIC = ["customer_id", "order_key", "status", "total_cents"]


def check_capacity(table) -> None:
    """Compare the formulas with what DynamoDB reports."""
    key = {"customer_id": "capacity-test", "order_key": "x"}
    # Has no total_cents or open_status, so it is in neither index and only the table is counted.
    item = key | {"note": "n" * 6000}
    size = sum(len(name) + len(value) for name, value in item.items())
    written = table.put_item(Item=item, ReturnConsumedCapacity="TOTAL")["ConsumedCapacity"]

    def read(strong: bool) -> float:
        reply = table.get_item(Key=key, ConsistentRead=strong, ReturnConsumedCapacity="TOTAL")
        return reply["ConsumedCapacity"]["CapacityUnits"]

    expect(
        written["CapacityUnits"] == write_units(size),
        f"writing {size:,} bytes used {write_units(size)} write units, as calculated",
    )
    expect(
        (read(True), read(False)) == (read_units(size, strong=True), read_units(size)),
        f"reading it used {read_units(size, strong=True)} units strongly consistent "
        f"and {read_units(size)} eventually consistent, as calculated",
    )
    code = error_code(lambda: table.put_item(Item=key | {"note": "n" * 400 * 1024}))
    expect(code == "ValidationException", "an item over 400 KB is refused; large objects go in S3")
    table.delete_item(Key=key)


def check_reads(table, client, items: list[dict]) -> None:
    mine = [item for item in items if item["customer_id"] == STRANGER]
    expect(len(mine) > 0, f"customer {STRANGER} has {len(mine)} orders")
    queried, query_units = shop.orders_of(table, STRANGER)
    scanned, scan_units = shop.scan_for(table, STRANGER)
    expect(len(queried) == len(scanned) == len(mine), "Query and Scan find the same orders")
    expect(
        query_units < scan_units,
        f"Query used {query_units:g} read units and Scan used {scan_units:g}",
    )
    since = "2026-06-01"
    recent, _ = shop.orders_of(table, SHOPPER, since)
    truth = [i for i in items if i["customer_id"] == SHOPPER and i["order_key"] >= since]
    expect(len(recent) == len(truth) > 0, "the sort key returns only orders since June 1")

    condition = Key("customer_id").eq(SHOPPER)
    everything, all_units = shop.read_all(table.query, KeyConditionExpression=condition)
    few, few_units = shop.read_all(
        table.query,
        KeyConditionExpression=condition,
        FilterExpression=Attr("status").eq("cancelled"),
    )
    expect(
        len(few) < len(everything) and few_units == all_units,
        f"a filter returned {len(few)} of {len(everything)} orders but used the same read units",
    )
    expect(
        shop.partiql_orders_of(client, table.name, STRANGER) == len(mine),
        "PartiQL returns the same orders with SQL",
    )


def check_indexes(table, items: list[dict]) -> None:
    totals = sorted((i["total_cents"] for i in items if i["customer_id"] == SHOPPER), reverse=True)
    expect(
        shop.largest_orders(table, SHOPPER, 3) == totals[:3],
        "the LSI returns a customer's three largest orders",
    )
    pending = {i["order_key"] for i in items if i.get("open_status") == "pending"}
    wait_until(
        lambda: {i["order_key"] for i in shop.open_orders(table, "pending")} == pending,
        "the GSI to catch up",
    )
    expect(True, f"the GSI returns the {len(pending)} pending orders of all customers")
    code = error_code(
        lambda: table.query(
            IndexName="open-orders",
            KeyConditionExpression=Key("open_status").eq("pending"),
            ConsistentRead=True,
        )
    )
    expect(code == "ValidationException", "a GSI cannot do strongly consistent reads")


def check_writes(table, item: dict) -> None:
    changed = item | {"status": "hacked"}
    key = {name: item[name] for name in ("customer_id", "order_key")}
    refused = not shop.put_if_new(table, changed)
    current = table.get_item(Key=key, ConsistentRead=True)["Item"]
    expect(
        refused and current["status"] == item["status"],
        "a conditional write refused to overwrite an existing order",
    )
    with ThreadPoolExecutor(10) as pool:
        list(pool.map(lambda _: shop.add_view(table, key), range(50)))
    views = table.get_item(Key=key, ConsistentRead=True)["Item"]["view_count"]
    expect(views == 50, "50 parallel updates of an atomic counter gave exactly 50")


def check_ttl(table, client) -> None:
    ttl = client.describe_time_to_live(TableName=table.name)["TimeToLiveDescription"]
    expect(
        ttl["TimeToLiveStatus"] == "ENABLED" and ttl["AttributeName"] == "expires_at",
        "TTL is on (the deletion itself can take days and is not waited for)",
    )
    base = {"customer_id": "ttl-test"}
    now = int(time.time())
    table.put_item(Item=base | {"order_key": "expired", "expires_at": now - 60})
    table.put_item(Item=base | {"order_key": "alive", "expires_at": now + 3600})
    visible = [i["order_key"] for i in shop.live_items(table, "ttl-test")]
    expect(visible == ["alive"], "a filter hides expired items that are not deleted yet")


def check_stream(table, stream_arn: str, item: dict) -> None:
    streams = boto3.client("dynamodbstreams", region_name=REGION)
    shards, start = [], {}
    while True:
        page = streams.describe_stream(StreamArn=stream_arn, **start)["StreamDescription"]
        shards += page["Shards"]
        if "LastEvaluatedShardId" not in page:
            break
        start = {"ExclusiveStartShardId": page["LastEvaluatedShardId"]}
    # Start listening at the end of every shard, then make one change.
    iterators = [
        streams.get_shard_iterator(
            StreamArn=stream_arn, ShardId=shard["ShardId"], ShardIteratorType="LATEST"
        )["ShardIterator"]
        for shard in shards
    ]
    key = {name: item[name] for name in ("customer_id", "order_key")}
    shop.close_order(table, key)

    def change() -> dict | None:
        for number, iterator in enumerate(iterators):
            if iterator is None:
                continue
            reply = streams.get_records(ShardIterator=iterator)
            iterators[number] = reply.get("NextShardIterator")
            for record in reply["Records"]:
                if record["dynamodb"]["Keys"]["order_key"]["S"] == item["order_key"]:
                    return record
        return None

    record = wait_until(change, "the stream record", interval=1)
    old, new = record["dynamodb"]["OldImage"], record["dynamodb"]["NewImage"]
    expect(
        (record["eventName"], old["status"]["S"], new["status"]["S"])
        == ("MODIFY", item["status"], "delivered"),
        f"the stream reported the change from {item['status']} to delivered",
    )
    wait_until(
        lambda: all(
            i["order_key"] != item["order_key"]
            for i in shop.open_orders(table, item["open_status"])
        ),
        "the closed order to leave the GSI",
    )
    expect(True, "the closed order left the open-orders index")


def check_row_access(role_arn: str, table_name: str) -> None:
    session = assume_role(role_arn, REGION, tags={"customer_id": SHOPPER})
    table = session.resource("dynamodb").Table(table_name)

    def query(customer: str, columns: list[str] | None) -> str | None:
        request = {"KeyConditionExpression": Key("customer_id").eq(customer)}
        if columns:
            names = {f"#{i}": column for i, column in enumerate(columns)}
            request |= {
                "Select": "SPECIFIC_ATTRIBUTES",
                "ProjectionExpression": ", ".join(names),
                "ExpressionAttributeNames": names,
            }
        return error_code(lambda: table.query(**request))

    # First prove that the shopper can read, so the refusals below mean something.
    wait_until(lambda: query(SHOPPER, PUBLIC) is None, "the shopper's access")
    expect(True, "a shopper can read their own orders")
    denied = "AccessDeniedException"
    expect(query(STRANGER, PUBLIC) == denied, "but not another customer's orders")
    expect(query(SHOPPER, [*PUBLIC, "fraud_score"]) == denied, "nor the internal fraud_score")
    expect(query(SHOPPER, None) == denied, "nor all columns at once")
    expect(error_code(table.scan) == denied, "nor scan the table")


def check_throttling(table_name: str) -> None:
    # Retries are switched off, because the SDK would otherwise hide the throttling.
    client = boto3.client(
        "dynamodb", region_name=REGION, config=Config(retries={"total_max_attempts": 1})
    )
    item = {"id": {"S": "big"}, "data": {"S": "x" * 100 * 1024}}
    attempt, code = 0, None
    while code is None and attempt < 40:
        attempt += 1
        code = error_code(lambda: client.put_item(TableName=table_name, Item=item))
    expect(
        code == "ProvisionedThroughputExceededException",
        f"with 1 WCU, write number {attempt} of a 100 KB item was throttled",
    )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    client = boto3.client("dynamodb", region_name=REGION)
    table = boto3.resource("dynamodb", region_name=REGION).Table(out["table_name"])
    items = list(shop.to_items(store_module.generate(orders=2_000).orders))
    shop.load(table, items)
    print(f"loaded {len(items):,} orders")
    pending = next(i for i in items if i.get("open_status") == "pending")

    check_capacity(table)
    check_reads(table, client, items)
    check_indexes(table, items)
    check_writes(table, items[0])
    check_ttl(table, client)
    check_stream(table, out["stream_arn"], pending)
    check_row_access(out["shopper_role_arn"], out["table_name"])
    check_throttling(out["tiny_table_name"])
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
