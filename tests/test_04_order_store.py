import time

import boto3
import order_store as shop
import pytest
from capacity import KB, provisioned_rcu, provisioned_wcu, read_units, write_units
from moto import mock_aws

from labs_common import store


@pytest.fixture(scope="module")
def items():
    return list(shop.to_items(store.generate(orders=500).orders))


@pytest.fixture
def table(items, monkeypatch):
    """The orders table in a local imitation of DynamoDB. The credentials are fake."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    def keys(partition, sort):
        return [
            {"AttributeName": partition, "KeyType": "HASH"},
            {"AttributeName": sort, "KeyType": "RANGE"},
        ]

    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="orders",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=keys("customer_id", "order_key"),
            AttributeDefinitions=[
                {"AttributeName": "customer_id", "AttributeType": "S"},
                {"AttributeName": "order_key", "AttributeType": "S"},
                {"AttributeName": "total_cents", "AttributeType": "N"},
                {"AttributeName": "open_status", "AttributeType": "S"},
            ],
            LocalSecondaryIndexes=[
                {
                    "IndexName": "by-total",
                    "KeySchema": keys("customer_id", "total_cents"),
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                }
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "open-orders",
                    "KeySchema": keys("open_status", "order_key"),
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        shop.load(table, items)
        yield table


@pytest.mark.parametrize(
    ("rate", "kilobytes", "expected"), [(10, 2, 20), (6, 4.5, 30), (120 / 60, 2, 4)]
)
def test_write_capacity(rate, kilobytes, expected):
    assert provisioned_wcu(rate, int(kilobytes * KB)) == expected


@pytest.mark.parametrize(
    ("rate", "kilobytes", "strong", "expected"),
    [(10, 4, True, 10), (16, 12, False, 24), (10, 6, True, 20)],
)
def test_read_capacity(rate, kilobytes, strong, expected):
    assert provisioned_rcu(rate, kilobytes * KB, strong) == expected


def test_units_round_up_per_item():
    assert write_units(1) == 1
    assert write_units(KB + 1) == 2
    assert write_units(KB, transactional=True) == 2
    assert read_units(1) == 0.5
    assert read_units(4 * KB + 1, strong=True) == 2


def test_query_and_scan_agree(table, items):
    expected = sorted(i["order_key"] for i in items if i["customer_id"] == "C1")
    assert [i["order_key"] for i in shop.orders_of(table, "C1")[0]] == expected
    assert sorted(i["order_key"] for i in shop.scan_for(table, "C1")[0]) == expected
    since = [key for key in expected if key >= "2026-05"]
    assert [i["order_key"] for i in shop.orders_of(table, "C1", "2026-05")[0]] == since


def test_partiql_matches_query(table, items):
    client = boto3.client("dynamodb", region_name="us-east-1")
    count = sum(i["customer_id"] == "C1" for i in items)
    assert shop.partiql_orders_of(client, "orders", "C1") == count


def test_indexes(table, items):
    totals = sorted((i["total_cents"] for i in items if i["customer_id"] == "C1"), reverse=True)
    assert shop.largest_orders(table, "C1", 3) == totals[:3]
    pending = {i["order_key"] for i in items if i["status"] == "pending"}
    assert {i["order_key"] for i in shop.open_orders(table, "pending")} == pending


def test_closing_an_order_removes_it_from_the_sparse_index(table, items):
    item = next(i for i in items if i["status"] == "pending")
    key = {name: item[name] for name in ("customer_id", "order_key")}
    shop.close_order(table, key)
    assert table.get_item(Key=key)["Item"]["status"] == "delivered"
    assert item["order_key"] not in {i["order_key"] for i in shop.open_orders(table, "pending")}


def test_conditional_put_and_counter(table, items):
    key = {name: items[0][name] for name in ("customer_id", "order_key")}
    assert not shop.put_if_new(table, items[0] | {"status": "hacked"})
    assert table.get_item(Key=key)["Item"]["status"] == items[0]["status"]
    assert shop.put_if_new(table, items[0] | {"order_key": "new"})
    assert [shop.add_view(table, key) for _ in range(3)] == [1, 2, 3]


def test_expired_items_are_hidden(table):
    now = int(time.time())
    for name, extra in {
        "old": {"expires_at": now - 60},
        "new": {"expires_at": now + 60},
        "forever": {},
    }.items():
        table.put_item(Item={"customer_id": "T", "order_key": name} | extra)
    assert {i["order_key"] for i in shop.live_items(table, "T")} == {"new", "forever"}
