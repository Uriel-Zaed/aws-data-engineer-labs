"""Run the Iceberg features on Amazon S3 Tables: make demo P=03"""

from pathlib import Path

import boto3
from orders_table import NAME, run_all
from pyiceberg.catalog import Catalog, load_catalog
from pyiceberg.exceptions import ForbiddenError

from labs_common import store
from labs_common.aws import assume_role
from labs_common.checks import expect, terraform_outputs, wait_until

REGION = "us-east-1"


def connect(session: boto3.Session, table_bucket_arn: str) -> Catalog:
    """Open the table bucket through its Iceberg REST endpoint, which any Iceberg tool can use."""
    keys = session.get_credentials().get_frozen_credentials()
    return load_catalog(
        "s3tables",
        **{
            "type": "rest",
            "uri": f"https://s3tables.{REGION}.amazonaws.com/iceberg",
            "warehouse": table_bucket_arn,
            "rest.sigv4-enabled": "true",
            "rest.signing-name": "s3tables",
            "rest.signing-region": REGION,
            "client.region": REGION,
            "client.access-key-id": keys.access_key,
            "client.secret-access-key": keys.secret_key,
            "client.session-token": keys.token,
        },
    )


def is_denied(error: Exception) -> bool:
    text = str(error).lower()
    return isinstance(error, ForbiddenError) or "access denied" in text or "access_denied" in text


def check_analyst(role_arn: str, table_bucket_arn: str, expected_rows: int) -> None:
    session = assume_role(role_arn, REGION)
    last_error: list[Exception] = []

    def load():
        # The role's permissions can take a few seconds to apply. Only that error is retried.
        try:
            table = connect(session, table_bucket_arn).load_table(NAME)
            return table, table.scan().to_arrow()
        except Exception as error:
            if not is_denied(error):
                raise
            last_error[:] = [error]
            return None

    try:
        table, rows = wait_until(load, "the analyst's read access")
    except SystemExit:
        print(f"last error: {last_error}")
        raise
    expect(len(rows) == expected_rows, "the analyst can read the table")

    try:
        table.append(rows.slice(0, 1))
        denied = False
    except Exception as error:
        denied = is_denied(error)
        if not denied:
            raise
    expect(denied, "the analyst cannot add rows to it")


def check_maintenance(table_bucket_arn: str) -> None:
    # AWS runs these jobs in the background, hours later, so only the settings can be checked.
    namespace, name = NAME.split(".")
    jobs = boto3.client("s3tables", region_name=REGION).get_table_maintenance_configuration(
        tableBucketARN=table_bucket_arn, namespace=namespace, name=name
    )["configuration"]
    expect(
        all(
            jobs[job]["status"] == "enabled"
            for job in ("icebergCompaction", "icebergSnapshotManagement")
        ),
        "AWS will compact files and expire snapshots by itself (settings only, not waited for)",
    )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    bucket = out["table_bucket_arn"]
    table = run_all(connect(boto3.Session(), bucket), store.generate().orders)
    rows = table.scan().count()
    check_analyst(out["analyst_role_arn"], bucket, rows)
    table.refresh()
    expect(
        table.scan().count() == rows,
        "the refused write left the table unchanged",
    )
    check_maintenance(bucket)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
