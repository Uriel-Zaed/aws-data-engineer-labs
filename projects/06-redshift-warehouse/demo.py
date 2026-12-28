"""Run the warehouse on real Redshift Serverless: make demo P=06"""

from pathlib import Path

import boto3
import warehouse as wh
from botocore.exceptions import ClientError

from labs_common import store as store_module
from labs_common.checks import expect, terraform_outputs, wait_until
from labs_common.redshift import QueryError, Redshift

REGION = "us-east-1"
USD_PER_RPU_HOUR = 0.375


def failure(action) -> QueryError | None:
    """Run some SQL that should fail and return the error."""
    try:
        action()
    except QueryError as error:
        return error
    return None


def check_guards(workgroup: str) -> None:
    """Before the first query: is everything that limits the bill really in place?"""
    api = boto3.client("redshift-serverless", region_name=REGION)
    group = api.get_workgroup(workgroupName=workgroup)["workgroup"]
    settings = {p["parameterKey"]: p["parameterValue"] for p in group["configParameters"]}
    expect(
        (group["baseCapacity"], group["maxCapacity"]) == (4, 4)
        and settings["max_query_execution_time"] == "300",
        "the workgroup has 4 RPU, cannot grow, and stops queries after 5 minutes",
    )
    limits = api.list_usage_limits(resourceArn=group["workgroupArn"])["usageLimits"]
    expect(
        [(x["usageType"], x["amount"], x["breachAction"]) for x in limits]
        == [("serverless-compute", 4, "deactivate")],
        "a usage limit switches it off after 4 RPU-hours",
    )
    expect(not group["publiclyAccessible"], "it is not reachable from the internet")


def connect(out: dict[str, str]) -> Redshift:
    db = Redshift(out["workgroup"], out["database"], out["admin_secret_arn"], REGION)

    def answers() -> bool:
        try:
            return db.run("select 1 as one").value() == 1
        except (QueryError, ClientError) as error:
            print(f"not ready yet: {error}")
            return False

    wait_until(answers, "the first answer from Redshift", timeout=180, interval=10)
    expect(True, "SQL works through the Data API, without a network connection to the warehouse")
    return db


def check_copy(db: Redshift, store, bucket: str, role: str) -> None:
    db.run_all(wh.statements("01_tables"))
    db.run_all(wh.statements("02_copy", bucket=bucket, role=role))
    counts = db.run(
        "select (select count(*) from stage_orders) as orders,"
        " (select count(*) from stage_items) as items, (select count(*) from products) as products"
    ).rows[0]
    truth = {
        "orders": len(store.orders),
        "items": len(store.order_items),
        "products": len(store.products),
    }
    expect(counts == truth, f"COPY loaded all rows from Parquet: {counts}")

    error = failure(
        lambda: db.run(
            f"copy products from 's3://{bucket}/private/products/' iam_role '{role}'"
            " format as parquet"
        )
    )
    text = str(error).lower().replace(" ", "")
    print(f"    Redshift says: {error}")
    expect(
        error is not None and ("accessdenied" in text or "403" in text),
        "COPY of the same file from private/ is refused: the role may not read there",
    )

    copy = f"copy prices from 's3://{bucket}/raw/prices/prices.csv' iam_role '{role}' format as csv"
    error = failure(lambda: db.run(copy))
    rows = db.run("select count(*) from prices").value()
    expect(
        error is not None and rows == 0, "one bad line makes a whole COPY fail, with 0 rows loaded"
    )
    details = wait_until(
        lambda: (
            db.run(
                "select line_number, trim(column_name) as column_name,"
                " trim(error_message) as error_message from sys_load_error_detail"
                " where file_name like '%/raw/prices/prices.csv%' order by start_time desc limit 1"
            ).rows
        ),
        "the load error details",
    )[0]
    expect(
        (details["line_number"], details["column_name"]) == (3, "price_cents"),
        f"SYS_LOAD_ERROR_DETAIL names line 3, column price_cents: {details['error_message']}",
    )
    db.run(f"{copy} maxerror 2")
    rows = db.run("select count(*) from prices").value()
    expect(rows == 3, "with MAXERROR the other 3 lines are loaded")


def generate(db: Redshift, store, truth: wh.Expected) -> None:
    """Multiply the data inside Redshift, which also shows that the Data API does not wait."""
    values = wh.generation_values(store)
    sales = {"base_items": len(store.order_items), **values}
    statement = db.submit(wh.statements("04_sales", table="sales", **sales)[0])
    status = db.status(statement)
    expect(status in ("SUBMITTED", "PICKED", "STARTED"), f"submitting returns at once: {status}")
    db.wait(statement)

    db.run(wh.statements("04_sales", table="sales_even", **sales)[0])
    db.run(wh.statements("03_orders", **values)[0])
    db.run_all(
        [
            "insert into products_even select * from products",
            "create table orders_by_customer distkey (customer_id) as"
            " select order_id, customer_id from orders",
        ]
    )
    # The planner needs to know the table sizes to make sensible plans.
    for table in ("orders", "sales", "sales_even", "products", "products_even"):
        db.run(f"analyze {table}")
    made = db.run(
        "select (select count(*) from orders) as orders, (select count(*) from sales) as sales,"
        " (select sum(amount_cents) from sales) as cents,"
        " (select sum(amount_cents) from sales_even) as cents_even"
    ).rows[0]
    expect(
        made
        == {
            "orders": truth.orders,
            "sales": truth.sales,
            "cents": truth.cents,
            "cents_even": truth.cents,
        },
        f"INSERT ... SELECT made {truth.orders:,} orders and {truth.sales:,} sales, all correct",
    )


def check_design(db: Redshift) -> None:
    rows = db.run(
        'select "table" as name, diststyle, sortkey1, size as mb, skew_rows'
        " from svv_table_info where \"schema\" = 'public' order by 1"
    ).rows
    tables = {row["name"]: row for row in rows}
    for row in rows:
        print(
            f"    {row['name']:<20}{row['diststyle']:<20}{row['mb']:>6} MB  skew {row['skew_rows']}"
        )
    expect(
        tables["products"]["diststyle"] == "ALL"
        and tables["sales"]["diststyle"] == "KEY(order_id)"
        and tables["sales_even"]["diststyle"] == "EVEN"
        and tables["stage_items"]["diststyle"].startswith("AUTO("),
        "tables use the styles ALL, KEY and EVEN, and AUTO where we chose nothing",
    )
    good, bad = (float(tables[t]["skew_rows"] or 1) for t in ("orders", "orders_by_customer"))
    expect(
        bad > good * 1.2,
        f"customer_id is a bad key: the fullest slice has {bad} times the rows of the emptiest,"
        f" against {good} for order_id",
    )


def check_distribution(db: Redshift, truth: wh.Expected) -> None:
    together = wh.JOIN_ORDERS.format(sales="sales")
    apart = wh.JOIN_ORDERS.format(sales="sales_even")
    plans = {name: db.explain(sql) for name, sql in {"key": together, "even": apart}.items()}
    expect(
        not wh.moves_rows(plans["key"]) and wh.moves_rows(plans["even"]),
        f"the plan for a shared key is {wh.join_labels(plans['key'])[0]},"
        f" without it {wh.join_labels(plans['even'])[0]}",
    )
    a, b = db.run(together), db.run(apart)
    expect(a.rows == b.rows == [truth.cancelled], "both joins give the same, correct answer")
    moved = [wh.rows_moved(db.steps(result.query_id)) for result in (a, b)]
    expect(
        moved[0] == 0 < moved[1],
        f"SYS_QUERY_DETAIL agrees: {moved[0]} rows moved with a shared key, {moved[1]:,} without",
    )
    copied = db.explain(wh.BY_CATEGORY.format(sales="sales", products="products"))
    spread = db.explain(wh.BY_CATEGORY.format(sales="sales", products="products_even"))
    expect(
        not wh.moves_rows(copied) and wh.moves_rows(spread),
        f"a small table with style ALL joins with {wh.join_labels(copied)[0]},"
        f" with EVEN it needs {wh.join_labels(spread)[0]}",
    )


def check_sort_key(db: Redshift, truth: wh.Expected) -> None:
    """Redshift can only skip whole blocks, so this needs a slice with more than one of them."""
    db.run_all(
        wh.statements("07_one_slice", table="slice_sorted", sort="sortkey (sold_at)")
        + wh.statements("07_one_slice", table="slice_unsorted", sort="")
    )
    names = ("sales", "slice_sorted", "slice_unsorted")
    results = {name: db.run(wh.ONE_DAY.format(sales=name)) for name in names}
    expect(
        all(result.rows == [truth.day] for result in results.values()),
        f"every table finds the same {truth.day['lines']:,} sales of one day",
    )
    read = {name: wh.scanned(db.steps(result.query_id)) for name, result in results.items()}
    expect(
        read["slice_sorted"] < read["slice_unsorted"] / 10,
        f"on one slice, the sort key cuts the rows read from {read['slice_unsorted']:,}"
        f" to {read['slice_sorted']:,}",
    )
    # Not a check: it depends on how many slices AWS gives the workgroup.
    print(f"    spread over all slices, the sorted table still reads {read['sales']:,} rows")


def check_materialized_view(db: Redshift, truth: wh.Expected) -> None:
    # Measure the plain query first. Once the view exists, Redshift may quietly use it instead.
    plain = db.run(wh.BY_MONTH)
    db.run(f"create materialized view sales_by_month auto refresh no as {wh.BY_MONTH}")
    view = db.run("select sale_month, lines, cents from sales_by_month")

    def by_month(rows: list[dict]) -> list[tuple]:
        return sorted(tuple(row.values()) for row in rows)

    expect(
        by_month(plain.rows) == by_month(view.rows) and len(view.rows) == len(wh.MONTHS),
        "the materialized view gives the same result as its query",
    )
    before, after = (wh.scanned(db.steps(r.query_id)) for r in (plain, view))
    expect(after < before / 1000, f"but reads {after:,} rows instead of {before:,}")

    db.run("insert into sales values (0, 0, 2, 1, '2026-01-15 12:00:00', 1, 12345)")
    total = "select sum(lines) as lines, sum(cents) as cents from sales_by_month"
    old = {"lines": truth.sales, "cents": truth.cents}
    expect(db.run(total).rows == [old], "a new sale is not in the view yet")
    db.run("refresh materialized view sales_by_month")
    new = {"lines": truth.sales + 1, "cents": truth.cents + 12345}
    expect(db.run(total).rows == [new], "REFRESH picks it up")
    status = wait_until(
        lambda: (
            db.run(
                "select trim(status) as status from sys_mv_refresh_history"
                " where trim(mv_name) = 'sales_by_month' order by start_time desc limit 1"
            ).rows
        ),
        "the refresh history",
    )[0]["status"]
    print(f"    Redshift says: {status}")


def check_unload_and_spectrum(db: Redshift, out: dict[str, str]) -> None:
    bucket, role = out["bucket"], out["role_arn"]
    db.run(wh.statements("05_unload", bucket=bucket, role=role)[0])
    pages = (
        boto3.client("s3", region_name=REGION)
        .get_paginator("list_objects_v2")
        .paginate(Bucket=bucket, Prefix="export/sales/")
    )
    keys = [item["Key"] for page in pages for item in page.get("Contents", [])]
    expect(
        {key.split("/")[2] for key in keys} == {f"sale_month={month}" for month in wh.MONTHS},
        f"UNLOAD wrote {len(keys)} Parquet files in {len(wh.MONTHS)} month folders",
    )

    for statement in wh.statements(
        "06_lake",
        bucket=bucket,
        role=role,
        glue_database=out["glue_database"],
        partitions=wh.partitions(bucket),
    ):
        db.run(statement)  # one by one: external tables cannot be changed in a transaction
    full = db.run(wh.BY_CATEGORY.format(sales="lake.sales", products="products"))
    local = db.run(wh.BY_CATEGORY.format(sales="sales", products="products"))

    def totals(rows: list[dict]) -> dict[str, int]:
        return {row["category"]: row["cents"] for row in rows}

    expect(
        totals(full.rows) == totals(local.rows) and len(full.rows) > 1,
        "Spectrum joins the files in S3 with a local table, and the totals match",
    )
    month = wh.MONTHS[2]
    pruned = db.run(f"select sum(amount_cents) from lake.sales where sale_month = '{month}'")
    truth = db.run(
        f"select sum(amount_cents) from sales where to_char(sold_at, 'YYYY-MM') = '{month}'"
    )
    expect(pruned.value() == truth.value(), "one month in S3 adds up to the same month in Redshift")

    def scan(query_id: int) -> dict:
        def read() -> list[dict]:
            rows = db.run(
                "select max(qualified_partitions) as partitions, sum(scanned_files) as files"
                f" from sys_external_query_detail where query_id = {query_id}"
            ).rows
            return rows if rows[0]["partitions"] is not None else []

        return wait_until(read, "the Spectrum details")[0]

    everything, one = scan(full.query_id), scan(pruned.query_id)
    expect(
        (everything["partitions"], one["partitions"]) == (len(wh.MONTHS), 1)
        and one["files"] < everything["files"],
        f"the month filter read 1 of {len(wh.MONTHS)} partitions:"
        f" {one['files']} files instead of {everything['files']}",
    )


def check_vacuum(db: Redshift, truth: wh.Expected) -> None:
    # sales_even has no materialized view. VACUUM keeps rows that a view still has to process.
    stored = """select tbl_rows from svv_table_info where "table" = 'sales_even'"""
    deleted = db.run("delete from sales_even where customer_id = 1").row_count
    left = db.run("select count(*) from sales_even").value()
    expect(
        deleted == truth.wholesale_sales and left == truth.sales - deleted,
        f"DELETE removed the {deleted:,} sales of one customer",
    )
    print(f"    rows still stored: {db.run(stored).value():,}, visible: {left:,}")
    db.run("vacuum delete only sales_even to 100 percent")
    wait_until(lambda: db.run(stored).value() == left, "VACUUM to show in SVV_TABLE_INFO")
    # Redshift also vacuums by itself, so count both kinds.
    reclaimed = "select coalesce(sum(reclaimed_rows), 0) from sys_vacuum_history"
    wait_until(
        lambda: db.run(f"{reclaimed} where trim(table_name) = 'sales_even'").value() >= deleted,
        "the vacuum history",
    )
    expect(True, "the rows were only marked as deleted; VACUUM removed them from storage")


def check_grants(db: Redshift) -> None:
    def as_analyst(sql: str) -> QueryError | None:
        return failure(lambda: db.run_all(["set session authorization analyst", sql]))

    columns = "(product_id, category)"
    allowed = "select count(category) from products"
    db.run(f"grant select {columns} on products to analyst")
    expect(as_analyst(allowed) is None, "after GRANT the analyst reads two columns of products")
    denied = "permission denied"
    error = as_analyst("select max(price_cents) from products")
    expect(error is not None and denied in str(error), "but not the price column")
    db.run(f"revoke select {columns} on products from analyst")
    error = as_analyst(allowed)
    expect(error is not None and denied in str(error), "after REVOKE the same query is refused")


def check_cancel(db: Redshift) -> None:
    statement = db.submit(wh.ENDLESS)
    wait_until(
        lambda: db.status(statement) not in ("SUBMITTED", "PICKED"),
        "the query to start",
        interval=1,
    )
    db.cancel(statement)
    error = failure(lambda: db.wait(statement))
    expect(error is not None and error.status == "ABORTED", "a running query can be cancelled")


def check_history(db: Redshift) -> None:
    rows = wait_until(
        lambda: (
            db.run(
                "select trim(status) as status, count(*) as queries"
                " from sys_query_history group by 1 order by 1"
            ).rows
        ),
        "the query history",
    )
    counts = {row["status"]: row["queries"] for row in rows}
    expect(
        counts.get("success", 0) > 0 and counts.get("failed", 0) > 0,
        f"SYS_QUERY_HISTORY has every query, failed ones too: {counts}",
    )
    seconds = db.charged_rpu_seconds()
    print(
        f"    charged so far: {seconds:,} RPU-seconds,"
        f" about ${seconds / 3600 * USD_PER_RPU_HOUR:.2f} (the last minutes can be missing)"
    )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    check_guards(out["workgroup"])

    # Prepare everything that needs no warehouse first, because Redshift is billed by the second.
    store = store_module.generate()
    truth = wh.expected(store)
    s3 = boto3.client("s3", region_name=REGION)
    for key, body in wh.files_to_load(store).items():
        s3.put_object(Bucket=out["bucket"], Key=key, Body=body)

    db = connect(out)
    check_copy(db, store, out["bucket"], out["role_arn"])
    generate(db, store, truth)
    check_design(db)
    check_distribution(db, truth)
    check_sort_key(db, truth)
    check_materialized_view(db, truth)
    check_unload_and_spectrum(db, out)
    check_vacuum(db, truth)
    check_grants(db)
    check_cancel(db)
    check_history(db)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
