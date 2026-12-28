"""The SQL behind the demo, the data it loads, and the results it should give."""

import re
from collections.abc import Iterator

import pandas as pd

from labs_common.aurora import Database
from labs_common.store import Store

READER = "redshift_reader"
SHARE = "sales_share"
SHARED_DB = "sales_db"
STOCK = 100  # of every product at the start
NO_EMAIL = (3, 50, 120)  # customers without an address
BATCH_ROWS = 10  # the limit of the second Lambda UDF
INSERT_ROWS = 1_000  # keeps a statement far below the Data API's 200 KB


# Data


def customers(store: Store) -> pd.DataFrame:
    """The customers with untidy addresses, a few missing ones, and the masked form of each.

    Every address has its own domain, so that a result in the wrong row cannot go unnoticed.
    """
    ids = store.customers["customer_id"]
    letters = [chr(ord("a") + i % 26) for i in ids]
    table = pd.DataFrame(
        {
            "customer_id": ids,
            "email": [
                f" {x.upper()}nn.{i}@Shop{i}.Example" for x, i in zip(letters, ids, strict=True)
            ],
            "country": store.customers["country"],
            "masked": [f"{x}***@shop{i}.example" for x, i in zip(letters, ids, strict=True)],
        }
    )
    table[["email", "masked"]] = table[["email", "masked"]].astype(object)
    table.loc[ids.isin(NO_EMAIL), ["email", "masked"]] = None
    return table


def items(store: Store) -> pd.DataFrame:
    return store.order_items[["order_id", "product_id", "quantity", "unit_price_cents"]]


def cents_by_category(store: Store) -> dict[str, int]:
    lines = store.order_items.merge(store.products, on="product_id")
    lines["cents"] = lines["quantity"] * lines["unit_price_cents"]
    return {name: int(cents) for name, cents in lines.groupby("category")["cents"].sum().items()}


# Aurora: the live products, and a user for Redshift


def create_products(db: Database, store: Store) -> None:
    db.run("DROP TABLE IF EXISTS products")
    db.run(
        """CREATE TABLE products (
            product_id integer PRIMARY KEY,
            sku varchar(16) NOT NULL,
            category varchar(16) NOT NULL,
            price_cents integer NOT NULL,
            stock integer NOT NULL
        )"""
    )
    db.insert("products", store.products.assign(stock=STOCK).to_dict("records"))
    db.run("ANALYZE products")


def set_reader(db: Database, password: str, encryption: str) -> None:
    """Create or change the user that Redshift signs in with. It may only read the products."""
    if not re.fullmatch(r"[A-Za-z0-9]+", password):
        raise ValueError("the password must be letters and digits, because it goes into the SQL")
    exists = db.run("SELECT 1 AS found FROM pg_roles WHERE rolname = :name", name=READER)
    with db.transaction() as tx:
        tx.run("SELECT set_config('password_encryption', :how, true) AS how", how=encryption)
        verb = "ALTER" if exists else "CREATE"
        tx.run(f"{verb} ROLE {READER} LOGIN PASSWORD '{password}'")
        tx.run(f"GRANT SELECT ON products TO {READER}")


# Redshift


def literal(value: object) -> str:
    """Write a value as SQL. The Data API can neither send NULL nor many rows as parameters."""
    if value is None or value != value:  # NaN differs from itself
        return "null"
    if isinstance(value, str):
        return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"
    return str(int(value))


def inserts(table: str, frame: pd.DataFrame) -> Iterator[str]:
    """INSERT statements with many rows each."""
    rows = [f"({','.join(map(literal, row))})" for row in frame.itertuples(index=False)]
    for start in range(0, len(rows), INSERT_ROWS):
        yield f"insert into {table} values {','.join(rows[start : start + INSERT_ROWS])}"


CREATE_SALES = [
    "drop schema if exists sales cascade",
    "create schema sales",
    "create table sales.customers (customer_id integer, email varchar(256), country varchar(2))",
    """create table sales.order_items (
        order_id integer, product_id integer, quantity integer, unit_price_cents integer
    )""",
]


def _safe(value: str) -> str:
    if not re.fullmatch(r"[\w:/.+=@-]+", value):
        raise ValueError(f"unsafe value: {value!r}")
    return value


def live_schema(host: str, database: str, role: str, secret: str) -> list[str]:
    """Make the tables of Aurora appear in Redshift as the schema "live". Nothing is copied."""
    return [
        "drop schema if exists live",
        f"""create external schema live from postgres
        database '{_safe(database)}' schema 'public' uri '{_safe(host)}' port 5432
        iam_role '{_safe(role)}' secret_arn '{_safe(secret)}'""",
    ]


# Sales are in Redshift, categories in Aurora.
LIVE_JOIN = """
select p.category, sum(i.quantity * i.unit_price_cents) as cents
from sales.order_items i join live.products p on p.product_id = i.product_id
group by p.category"""

PRODUCTS = "select product_id, price_cents from {table} order by product_id"


def one_category(name: str) -> str:
    return f"select product_id, sku from live.products where category = {literal(name)}"


# What Redshift asked Aurora, and how many rows came back.
REMOTE_QUERIES = """
select trim(external_query_text) as sql, returned_rows as received
from sys_external_query_detail
where query_id = {query_id} and trim(source_type) = 'PG'"""


def share(consumer_namespace: str) -> list[str]:
    """On the producer: share a schema with one namespace. Adding a schema adds no tables."""
    return [
        f"create datashare {SHARE}",
        f"alter datashare {SHARE} add schema sales",
        f"alter datashare {SHARE} add all tables in schema sales",
        f"grant usage on datashare {SHARE} to namespace '{_safe(consumer_namespace)}'",
    ]


def unshare(consumer_namespace: str) -> str:
    return f"revoke usage on datashare {SHARE} from namespace '{_safe(consumer_namespace)}'"


def open_share(producer_namespace: str) -> str:
    """On the consumer: a database that only points to the shared data."""
    return (
        f"create database {SHARED_DB} from datashare {SHARE}"
        f" of namespace '{_safe(producer_namespace)}'"
    )


ITEM_TOTALS = """
select count(*) as items, sum(quantity * unit_price_cents) as cents from {table}"""


def lambda_function(name: str, types: str, function: str, role: str, options: str = "") -> str:
    return f"""create or replace external function {name}({types}) returns varchar stable
        lambda '{_safe(function)}' iam_role '{_safe(role)}' {options}""".rstrip()


def mask_customers(function: str) -> str:
    return (
        f"select customer_id, {function}(email) as masked"
        f" from {SHARED_DB}.sales.customers order by customer_id"
    )


# How often a query called Lambda, and with how many rows.
LAMBDA_CALLS = """
select sum(invocations) as calls, sum(total_rows) as sent
from sys_ludf_detail where query_id = {query_id}"""
