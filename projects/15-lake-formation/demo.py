"""Two analysts ask the same questions and get different answers: make demo P=15"""

import io
import time
from collections.abc import Callable
from pathlib import Path

import boto3

from labs_common.athena import Athena, QueryFailed
from labs_common.aws import assume_role
from labs_common.checks import error_code, expect, terraform_outputs
from labs_common.store import generate

REGION = "us-east-1"
TABLES = ["customers", "products"]
EVERYBODY = {"DataLakePrincipalIdentifier": "IAM_ALLOWED_PRINCIPALS"}
COUNTRIES = """
SELECT country, count(*) AS customers
FROM customers
GROUP BY country
ORDER BY country
"""


class Analyst:
    def __init__(self, database: str, role: str, workgroup: str):
        self.session = assume_role(role, REGION)
        self.athena = Athena(self.session, database, workgroup)

    def ask(self, sql: str) -> list[dict] | str:
        """The rows of the answer, or the reason why there is none."""
        try:
            return self.athena.run(sql).rows
        except QueryFailed as error:
            return str(error)

    def read_file(self, bucket: str, key: str) -> str | None:
        """Go around Athena, straight to a file. Returns the error code."""
        s3 = self.session.client("s3")
        return error_code(lambda: s3.get_object(Bucket=bucket, Key=key))


def settled[T](probe: Callable[[], T], good: Callable[[T], bool], timeout: float = 120) -> T:
    """New permissions need a moment. Repeat until the answer is good, or return the last one."""
    deadline = time.monotonic() + timeout
    while True:
        answer = probe()
        if good(answer) or time.monotonic() >= deadline:
            return answer
        time.sleep(5)


def refused(answer: list[dict] | str) -> bool:
    """Is this an error about access? Athena words it as if the thing did not exist."""
    words = ("not authorized", "permission", "cannot be resolved", "does not exist", "not found")
    return isinstance(answer, str) and any(word in answer.lower() for word in words)


def iam_decides(client, database: str, table: str, on: bool) -> None:
    """Switch the default on or off, in which everybody with IAM rights sees the whole table."""
    change = client.grant_permissions if on else client.revoke_permissions
    resource = {"Table": {"DatabaseName": database, "Name": table}}
    change(Principal=EVERYBODY, Resource=resource, Permissions=["ALL"])


def upload(out: dict, store) -> None:
    s3 = boto3.client("s3", region_name=REGION)
    for name in TABLES:
        body = io.BytesIO()
        getattr(store, name).to_parquet(body, index=False)
        s3.put_object(Bucket=out["bucket"], Key=f"lake/{name}/{name}.parquet", Body=body.getvalue())


def check_default(regional: Analyst, everywhere: list[dict]) -> None:
    print("the default: a filter exists, but IAM alone decides")
    answer = settled(lambda: regional.ask(COUNTRIES), lambda rows: rows == everywhere)
    expect(answer == everywhere, "the regional analyst sees every country, despite the filter")


def check_filter(regional: Analyst, marketing: Analyst, everywhere: list[dict], home: str) -> None:
    print("from now on Lake Formation decides, and both ask the same question")
    own = [row for row in everywhere if row["country"] == home]
    answer = settled(lambda: regional.ask(COUNTRIES), lambda rows: rows == own)
    print(f"    regional: {answer}")
    expect(answer == own, f"the regional analyst sees only {home}, without a WHERE in the query")
    answer = settled(lambda: marketing.ask(COUNTRIES), lambda rows: rows == everywhere)
    print(f"    marketing: {answer}")
    expect(answer == everywhere, "the marketing analyst sees every country")


def check_columns(regional: Analyst, marketing: Analyst) -> None:
    print("personal data")
    everything = "SELECT * FROM customers LIMIT 5"
    rows = regional.ask(everything)
    expect(
        isinstance(rows, list) and "email" in rows[0], "the regional analyst sees email addresses"
    )
    rows = marketing.ask(everything)
    expect(
        isinstance(rows, list) and set(rows[0]) == {"customer_id", "country"},
        "for the marketing analyst, SELECT * simply has no column email",
    )
    answer = marketing.ask("SELECT email FROM customers LIMIT 5")
    print(f"    Athena says: {str(answer)[:200]}")
    expect(refused(answer), "asking for the column by name fails")


def check_labels(regional: Analyst, marketing: Analyst, out: dict, client, products: int) -> None:
    print("a table that no grant mentions by name")
    question = "SELECT count(*) AS products, max(price_cents) AS highest FROM products"
    answer = marketing.ask(question)
    expect(
        isinstance(answer, list) and answer[0]["products"] == products,
        "the marketing analyst can read it, because it inherits the label of the database",
    )
    answer = regional.ask(question)
    print(f"    Athena says: {str(answer)[:200]}")
    expect(refused(answer), "the regional analyst cannot, although IAM would allow it")

    column = {
        "TableWithColumns": {
            "DatabaseName": out["database"],
            "Name": "products",
            "ColumnNames": ["price_cents"],
        }
    }
    personal = {"Resource": column, "LFTags": [{"TagKey": out["tag"], "TagValues": ["personal"]}]}
    failures = client.add_lf_tags_to_resource(**personal)["Failures"]
    try:
        answer = settled(lambda: marketing.ask(question), refused)
        still = marketing.ask("SELECT count(*) AS products FROM products")
        expect(
            not failures and refused(answer) and still == [{"products": products}],
            "a new label hides a column at once, and no grant had to change",
        )
    finally:
        client.remove_lf_tags_from_resource(**personal)


def check_files(analysts: dict[str, Analyst], bucket: str) -> None:
    print("around Lake Formation")
    codes = {a.read_file(bucket, "lake/customers/customers.parquet") for a in analysts.values()}
    expect(codes == {"AccessDenied"}, "nobody can read the files in S3 directly")
    found = boto3.client("s3", region_name=REGION).list_objects_v2(
        Bucket=bucket, Prefix="results/regional/"
    )
    result = next(item["Key"] for item in found["Contents"] if item["Key"].endswith(".csv"))
    expect(
        analysts["regional"].read_file(bucket, result) is None
        and analysts["marketing"].read_file(bucket, result) == "AccessDenied",
        "results are not protected by Lake Formation, so IAM keeps them apart",
    )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    store = generate(orders=5_000)
    counts = store.customers.groupby("country").size().sort_index()
    everywhere = [{"country": name, "customers": int(count)} for name, count in counts.items()]
    client = boto3.client("lakeformation", region_name=REGION)

    upload(out, store)
    analysts = {
        name: Analyst(out["database"], who["role"], who["workgroup"])
        for name, who in out["analysts"].items()
    }
    regional, marketing = analysts["regional"], analysts["marketing"]
    check_default(regional, everywhere)
    switched = []
    try:
        for table in TABLES:
            iam_decides(client, out["database"], table, on=False)
            switched.append(table)
        check_filter(regional, marketing, everywhere, out["region_of_analyst"])
        check_columns(regional, marketing)
        check_labels(regional, marketing, out, client, len(store.products))
        check_files(analysts, out["bucket"])
    finally:
        # As Terraform left it, so that the demo can run again.
        for table in switched:
            iam_decides(client, out["database"], table, on=True)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
