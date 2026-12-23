"""The DynamoDB operations behind the demo. The tests run them against a local imitation."""

import time
from collections.abc import Iterator

import pandas as pd
from boto3.dynamodb.conditions import Attr, Key

from labs_common.checks import error_code

OPEN = ("pending", "shipped")


def customer_key(customer_id: int) -> str:
    return f"C{customer_id}"


def to_items(orders: pd.DataFrame) -> Iterator[dict]:
    for row in orders.itertuples():
        item = {
            "customer_id": customer_key(row.customer_id),
            "order_key": f"{row.ordered_at:%Y-%m-%dT%H:%M:%S}#{row.order_id}",
            "status": row.status,
            "total_cents": row.total_cents,
            "fraud_score": row.order_id % 100,  # internal: shoppers must not see it
        }
        if row.status in OPEN:
            item["open_status"] = row.status  # its absence keeps other orders out of the GSI
        yield item


def load(table, items: list[dict]) -> None:
    """BatchWriteItem, 25 at a time. batch_writer also resends unprocessed items."""
    with table.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)


def read_all(operation, **request) -> tuple[list[dict], float]:
    """Follow the pages of a Query or Scan (1 MB each). Returns the items and units consumed."""
    items, units = [], 0.0
    while True:
        reply = operation(ReturnConsumedCapacity="TOTAL", **request)
        items += reply["Items"]
        units += reply["ConsumedCapacity"]["CapacityUnits"]
        if "LastEvaluatedKey" not in reply:
            return items, units
        request["ExclusiveStartKey"] = reply["LastEvaluatedKey"]


def orders_of(table, customer: str, since: str = "") -> tuple[list[dict], float]:
    """Query: goes straight to one partition."""
    condition = Key("customer_id").eq(customer)
    if since:
        condition &= Key("order_key").gte(since)
    return read_all(table.query, KeyConditionExpression=condition)


def scan_for(table, customer: str) -> tuple[list[dict], float]:
    """Scan: reads the whole table and throws most of it away."""
    return read_all(table.scan, FilterExpression=Attr("customer_id").eq(customer))


def largest_orders(table, customer: str, how_many: int) -> list[int]:
    """LSI: the same customer's orders, sorted by total instead of date."""
    reply = table.query(
        IndexName="by-total",
        KeyConditionExpression=Key("customer_id").eq(customer),
        ScanIndexForward=False,
        Limit=how_many,
    )
    return [int(item["total_cents"]) for item in reply["Items"]]


def open_orders(table, status: str) -> list[dict]:
    """GSI: open orders of all customers, without touching the closed ones."""
    items, _ = read_all(
        table.query,
        IndexName="open-orders",
        KeyConditionExpression=Key("open_status").eq(status),
    )
    return items


def put_if_new(table, item: dict) -> bool:
    """Conditional write: refuse to overwrite an existing order."""
    code = error_code(
        lambda: table.put_item(Item=item, ConditionExpression=Attr("order_key").not_exists())
    )
    if code not in (None, "ConditionalCheckFailedException"):
        raise RuntimeError(f"unexpected error: {code}")
    return code is None


def add_view(table, key: dict) -> int:
    """Atomic counter: DynamoDB does the addition, so parallel updates are never lost."""
    reply = table.update_item(
        Key=key,
        UpdateExpression="ADD view_count :one",
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    return int(reply["Attributes"]["view_count"])


def close_order(table, key: dict) -> None:
    """Deliver an order. Removing open_status also removes it from the GSI."""
    table.update_item(
        Key=key,
        UpdateExpression="SET #s = :done REMOVE open_status",
        ExpressionAttributeNames={"#s": "status"},  # "status" is a reserved word
        ExpressionAttributeValues={":done": "delivered"},
    )


def partiql_orders_of(client, table_name: str, customer: str) -> int:
    """The same Query written in SQL. Without the key in WHERE it would be a Scan."""
    request = {
        "Statement": f'SELECT order_key FROM "{table_name}" WHERE customer_id = ?',
        "Parameters": [{"S": customer}],
    }
    count = 0
    while True:
        reply = client.execute_statement(**request)
        count += len(reply["Items"])
        if "NextToken" not in reply:
            return count
        request["NextToken"] = reply["NextToken"]


def live_items(table, customer: str) -> list[dict]:
    """Hide items whose TTL has passed. DynamoDB can take days to really delete them."""
    alive = Attr("expires_at").not_exists() | Attr("expires_at").gt(int(time.time()))
    items, _ = read_all(
        table.query,
        KeyConditionExpression=Key("customer_id").eq(customer),
        FilterExpression=alive,
    )
    return items
