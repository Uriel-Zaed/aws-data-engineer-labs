"""Query files in S3 with SQL, for less and less money: make demo P=13"""

from pathlib import Path

import boto3
import pandas as pd

from labs_common.athena import MB, Answer, Athena, QueryFailed
from labs_common.aws import assume_role
from labs_common.checks import error_code, expect, terraform_outputs, wait_until
from labs_common.store import generate

REGION = "us-east-1"
ORDERS = 60_000  # makes 600,000 clicks, or 25 MB of CSV
SQL = Path(__file__).parent / "sql"
COUNT = "SELECT count(*) AS clicks FROM {} WHERE month = ?"


def sql(name: str, **values: str) -> str:
    return (SQL / f"{name}.sql").read_text().format(**values)


def monthly(clicks: pd.DataFrame) -> dict[str, pd.DataFrame]:
    return dict(list(clicks.groupby(clicks["clicked_at"].dt.strftime("%Y-%m"))))


def top_products(clicks: pd.DataFrame) -> list[dict]:
    """The right answer to top_products.sql, calculated here."""
    views = clicks[clicks["event"] == "view"].groupby("product_id").size()
    top = views.reset_index(name="views").sort_values(
        ["views", "product_id"], ascending=[False, True]
    )
    return top.head(10).to_dict("records")


def show(what: str, answer: Answer) -> None:
    print(
        f"    {what}: read {answer.scanned / MB:.2f} MB in {answer.seconds:.1f} seconds,"
        f" ${answer.usd * 1e6:.0f} for a million such queries"
    )


def deliver(out: dict, month: str, clicks: pd.DataFrame) -> None:
    key = f"raw/clicks/month={month}/clicks.csv"
    body = clicks.to_csv(index=False, date_format="%Y-%m-%d %H:%M:%S").encode()
    boto3.client("s3", region_name=REGION).put_object(Bucket=out["bucket"], Key=key, Body=body)


def crawl(out: dict) -> None:
    glue = boto3.client("glue", region_name=REGION)
    glue.start_crawler(Name=out["crawler"])

    def ended() -> dict | None:
        crawler = glue.get_crawler(Name=out["crawler"])["Crawler"]
        return crawler.get("LastCrawl") if crawler["State"] == "READY" else None

    last = wait_until(ended, "the crawler", timeout=600, interval=5)
    if last["Status"] != "SUCCEEDED":
        raise SystemExit(f"FAILED: the crawler: {last.get('ErrorMessage', last['Status'])}")
    table = glue.get_table(DatabaseName=out["database"], Name="clicks")["Table"]
    columns = {c["Name"]: c["Type"] for c in table["StorageDescriptor"]["Columns"]}
    keys = [key["Name"] for key in table["PartitionKeys"]]
    print(f"    found columns {columns} and partitions by {keys}")
    expect(
        {"click_id", "clicked_at", "customer_id", "product_id", "event"} == columns.keys()
        and keys == ["month"],
        "the crawler wrote a table definition from nothing but the files",
    )


def check_partitions(out: dict, athena: Athena, months: dict[str, pd.DataFrame]) -> None:
    *known, new = months
    for month in known:
        deliver(out, month, months[month])
    print(f"{len(known)} months of clicks are in S3, and the crawler looks at them")
    crawl(out)
    counted = athena.run("SELECT month, count(*) AS clicks FROM clicks GROUP BY month").rows
    expect(
        {row["month"]: row["clicks"] for row in counted}
        == {month: len(months[month]) for month in known},
        "Athena counts every click in the CSV files",
    )

    deliver(out, new, months[new])
    before = athena.run(COUNT.format("clicks"), new).rows
    projected = athena.run(COUNT.format("clicks_projected"), new).rows
    expect(before == [{"clicks": 0}], "the crawled table does not see a month that came later")
    expect(
        projected == [{"clicks": len(months[new])}],
        "with partition projection the new month is there at once",
    )
    athena.run(f"ALTER TABLE clicks ADD IF NOT EXISTS PARTITION (month = '{new}')")
    expect(
        athena.run(COUNT.format("clicks"), new).rows == projected,
        "the crawled table sees it after its partition was added",
    )


def check_cost(out: dict, athena: Athena, months: dict[str, pd.DataFrame]) -> None:
    month = next(iter(months))
    right = top_products(months[month])
    by_time = (
        "clicked_at >= TIMESTAMP '2026-01-01 00:00:00'"
        " AND clicked_at < TIMESTAMP '2026-02-01 00:00:00'"
    )
    everything = athena.run(sql("top_products", source="clicks_projected", month=by_time))
    query = sql("top_products", source="clicks_projected", month="month = ?")
    partition = athena.run(query, month)
    athena.run(sql("clicks_parquet", bucket=out["bucket"]))
    query = sql("top_products", source="clicks_parquet", month="month = ?")
    parquet = athena.run(query, month, reuse_minutes=60)
    again = athena.run(query, month, reuse_minutes=60)

    answers = {
        "CSV, filter on the time": everything,
        "CSV, filter on the partition": partition,
        "Parquet, filter on the partition": parquet,
        "the same query again": again,
    }
    for what, answer in answers.items():
        show(what, answer)
    expect(
        all(answer.rows == right for answer in answers.values()),
        "four ways to ask for the top products of January give the same, right answer",
    )
    expect(partition.scanned < everything.scanned / 4, "a partition filter skips the other months")
    expect(
        parquet.scanned < partition.scanned / 4,
        "Parquet reads only the needed columns, and those are compressed",
    )
    expect(again.reused and again.scanned == 0, "a repeated query can reuse the last result")


def check_iceberg(out: dict, athena: Athena, clicks: pd.DataFrame, new: str) -> None:
    totals = "SELECT sum(views) AS views FROM product_views"
    athena.run(sql("product_views", bucket=out["bucket"], month=new))
    before = athena.run(totals).rows
    athena.run(sql("add_month", month=new))

    views = clicks[clicks["event"] == "view"].groupby("product_id").size()
    found = athena.run("SELECT product_id, views FROM product_views").rows
    expect(
        {row["product_id"]: row["views"] for row in found} == views.to_dict(),
        "MERGE added the new month to the totals of an Iceberg table",
    )
    snapshots = athena.run(
        'SELECT snapshot_id FROM "product_views$snapshots" ORDER BY committed_at LIMIT 1'
    ).rows
    past = athena.run(f"{totals} FOR VERSION AS OF {snapshots[0]['snapshot_id']}").rows
    expect(past == before != athena.run(totals).rows, "the totals from before can still be read")


def check_workgroups(out: dict, clicks: pd.DataFrame) -> None:
    session = assume_role(out["analyst_role_arn"], REGION)
    analyst = Athena(session, out["database"], out["analysts"])
    question = "SELECT count(DISTINCT customer_id) AS customers FROM {}"
    answer = analyst.run(question.format("clicks_parquet"))
    expect(
        answer.rows == [{"customers": clicks["customer_id"].nunique()}],
        "an analyst can query the Parquet table in their own workgroup",
    )
    problem = ""
    try:
        analyst.run(question.format("clicks_projected"))
    except QueryFailed as error:
        problem = str(error)
    print(f"    Athena says: {problem or 'nothing'}")
    expect(
        "limit" in problem.lower(),
        "the same question on all CSV files is stopped, because it reads more than 10 MB",
    )
    other = Athena(session, out["database"], out["engineers"])
    expect(
        error_code(lambda: other.run("SELECT 1 AS one")) == "AccessDeniedException",
        "an analyst cannot escape the limit through the workgroup of the engineers",
    )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    clicks = generate(orders=ORDERS).clicks
    months = monthly(clicks)
    athena = Athena(boto3.Session(region_name=REGION), out["database"], out["engineers"])
    check_partitions(out, athena, months)
    check_cost(out, athena, months)
    check_iceberg(out, athena, clicks, new=list(months)[-1])
    check_workgroups(out, clicks)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
