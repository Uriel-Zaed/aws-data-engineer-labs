"""Test what needs no Redshift. The generating SQL runs on DuckDB, which understands it too."""

import io
import re

import duckdb
import pyarrow.parquet as pq
import pytest
import warehouse as wh

from labs_common import store as store_module


@pytest.fixture(scope="module")
def store():
    return store_module.generate(orders=1_000)


@pytest.fixture(scope="module")
def db(store):
    """The tables, without Redshift's distribution and sort clauses, filled by the same SQL."""
    with duckdb.connect() as connection:
        for statement in wh.statements("01_tables"):
            if statement.startswith("create table"):
                connection.sql(re.sub(r"\) (diststyle|distkey).*$", ")", statement))
        for table, frame in {
            "stage_orders": store.orders,
            "stage_items": store.order_items,
            "products": store.products,
        }.items():
            connection.register("frame", frame)
            connection.sql(f"insert into {table} select * from frame")
        values = wh.generation_values(store)
        connection.sql(wh.statements("03_orders", **values)[0])
        for table in ("sales", "sales_even"):
            items = len(store.order_items)
            connection.sql(wh.statements("04_sales", table=table, base_items=items, **values)[0])
        yield connection


def one(db, sql):
    return db.sql(sql).df().iloc[0].astype(int).to_dict()


def test_generated_tables_match_the_expected_numbers(db, store):
    truth = wh.expected(store)
    assert one(db, "select count(*) n, count(distinct order_id) ids from orders") == {
        "n": truth.orders,
        "ids": truth.orders,
    }
    totals = "select count(*) n, count(distinct sale_id) ids, sum(amount_cents) cents from sales"
    assert one(db, totals) == {"n": truth.sales, "ids": truth.sales, "cents": truth.cents}
    wholesale = "select count(*) n from sales where customer_id = 1"
    assert one(db, wholesale) == {"n": truth.wholesale_sales}


def test_queries_match_the_expected_numbers(db, store):
    truth = wh.expected(store)
    assert one(db, wh.JOIN_ORDERS.format(sales="sales")) == truth.cancelled
    assert one(db, wh.ONE_DAY.format(sales="sales_even")) == truth.day
    assert truth.day["lines"] > 0
    rows = db.sql(wh.BY_CATEGORY.format(sales="sales", products="products")).fetchall()
    assert dict(rows) == truth.cents_by_category


def test_sales_fall_in_the_expected_months_and_follow_their_order(db):
    months = db.sql("select distinct strftime(sold_at, '%Y-%m') m from sales order by 1").fetchall()
    assert [m for (m,) in months] == wh.MONTHS
    different = (
        "select count(*) n from sales s join orders o using (order_id) where sold_at != ordered_at"
    )
    assert one(db, different) == {"n": 0}
    assert len(db.sql(wh.BY_MONTH).fetchall()) == len(wh.MONTHS)


def test_files_match_the_staging_tables(store):
    files = wh.files_to_load(store)
    ddl = "\n".join(wh.statements("01_tables"))
    for table, prefix in {
        "stage_orders": "raw/orders/",
        "stage_items": "raw/items/",
        "products": "raw/products/",
    }.items():
        # COPY from Parquet goes by position and needs exactly matching types.
        body = re.search(rf"create table {table} \((.*?)\n?\)(?: diststyle|\n|$)", ddl, re.S)[1]
        columns = [part.split()[:2] for part in body.split(", ")]
        parts = [pq.read_table(io.BytesIO(files[k])) for k in sorted(files) if k.startswith(prefix)]
        schema = parts[0].schema
        assert [name for name, _ in columns] == schema.names
        for name, kind in columns:
            arrow = str(schema.field(name).type)
            wanted = {"bigint": "int64", "timestamp": "timestamp[us]"}.get(kind)
            assert arrow == wanted if wanted else "string" in arrow, (name, kind, arrow)
    count = sum(pq.read_metadata(io.BytesIO(b)).num_rows for k, b in files.items() if "items" in k)
    assert count == len(store.order_items)


def test_sql_rendering():
    copies = wh.statements("02_copy", bucket="my-bucket", role="arn:aws:iam::123456789012:role/r")
    assert len(copies) == 3
    assert all("s3://my-bucket/raw/" in sql and "${" not in sql for sql in copies)
    assert not any("--" in sql for sql in copies)
    with pytest.raises(KeyError):
        wh.statements("02_copy", bucket="my-bucket")
    with pytest.raises(ValueError, match="unsafe"):
        wh.statements("02_copy", bucket="x'; drop table sales", role="r")


def test_lake_sql_registers_every_month():
    sql = wh.statements(
        "06_lake", bucket="b", role="r", glue_database="g", partitions=wh.partitions("b")
    )
    assert [s.split()[0] for s in sql] == ["create", "drop", "create", "alter"]
    assert sql[-1].count("partition (") == len(wh.MONTHS)


def test_reading_plans():
    colocated = """XN Aggregate  (cost=1..2 rows=1 width=8)
  ->  XN Hash Join DS_DIST_NONE  (cost=1..2 rows=1 width=8)
        ->  XN Seq Scan on sales s  (cost=0..1 rows=1 width=16)"""
    assert wh.join_labels(colocated) == ["DS_DIST_NONE"]
    assert not wh.moves_rows(colocated)
    assert not wh.moves_rows(colocated.replace("DS_DIST_NONE", "DS_DIST_ALL_NONE"))
    for label in ("DS_BCAST_INNER", "DS_DIST_INNER", "DS_DIST_OUTER", "DS_DIST_BOTH"):
        assert wh.moves_rows(colocated.replace("DS_DIST_NONE", label))
    with pytest.raises(ValueError, match="no join"):
        wh.moves_rows("XN Seq Scan on sales")


def test_reading_steps():
    def step(name, table, rows_in, rows_out):
        return {
            "step": name,
            "table_name": table,
            "input_rows": rows_in,
            "output_rows": rows_out,
            "blocks_read": 2,
        }

    steps = [
        step("scan", "shop.public.sales", 1000, 10),
        step("broadcast", "", 0, 10),
        step("scan", "", 10, 10),  # reads the broadcast rows, not a table
        step("scan", None, 10, None),
    ]
    assert wh.scanned(steps) == 1000
    assert wh.rows_moved(steps) == 10
    assert wh.rows_moved(steps[:1]) == 0
    with pytest.raises(ValueError, match="no table scan"):
        wh.scanned(steps[1:])


def test_both_one_slice_tables_differ_only_in_the_sort_key():
    make = [
        wh.statements("07_one_slice", table="t", sort=sort) for sort in ("sortkey (sold_at)", "")
    ]
    assert [len(sql) for sql in make] == [2, 2]
    assert make[0][0].removesuffix(" sortkey (sold_at)") == make[1][0]
    assert make[0][1] == make[1][1]
