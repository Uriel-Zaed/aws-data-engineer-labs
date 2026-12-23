"""Prove every feature of the lake against the real AWS services: make demo P=02"""

import json
from pathlib import Path

import boto3
from botocore.config import Config
from lake_files import curated_files, raw_files

from labs_common import store as store_module
from labs_common.checks import error_code, expect, terraform_outputs, wait_until

REGION = "us-east-1"
RAW_KEY = "raw/products/products.parquet"


def upload(s3, bucket: str) -> dict[str, bytes]:
    store = store_module.generate()
    files = raw_files(store) | curated_files(store.orders)
    for key, body in files.items():
        s3.put_object(Bucket=bucket, Key=key, Body=body)
    size = sum(map(len, files.values())) / 1e6
    print(f"uploaded {len(files)} files, {size:.1f} MB")
    return files


def read(s3, bucket: str, key: str, **options) -> bytes:
    return s3.get_object(Bucket=bucket, Key=key, **options)["Body"].read()


def check_encryption(s3, bucket: str, key_arn: str) -> None:
    head = s3.head_object(Bucket=bucket, Key=RAW_KEY)
    expect(
        head["ServerSideEncryption"] == "aws:kms" and head["SSEKMSKeyId"] == key_arn,
        "an upload that asked for no encryption was encrypted with our KMS key",
    )
    expect(head["BucketKeyEnabled"], "the bucket key is used, which means fewer KMS calls")


def check_byte_range(s3, bucket: str) -> None:
    tail = read(s3, bucket, RAW_KEY, Range="bytes=-4")
    expect(tail == b"PAR1", "a byte-range read fetched only the last 4 bytes of a Parquet file")


def check_versioning(s3, bucket: str, original: bytes) -> None:
    marker = s3.delete_object(Bucket=bucket, Key=RAW_KEY)
    code = error_code(lambda: read(s3, bucket, RAW_KEY))
    expect(marker["DeleteMarker"] and code == "NoSuchKey", "a deleted file looks gone")
    s3.delete_object(Bucket=bucket, Key=RAW_KEY, VersionId=marker["VersionId"])
    expect(
        read(s3, bucket, RAW_KEY) == original,
        "removing the delete marker brought the file back unchanged",
    )


def analyst_session(role_arn: str) -> boto3.Session:
    """Sign in as the analyst. A role that was just created can take a moment to work."""
    sts = boto3.client("sts", region_name=REGION)
    found = {}

    def assume() -> bool:
        def call() -> None:
            found.update(
                sts.assume_role(RoleArn=role_arn, RoleSessionName="demo", DurationSeconds=900)
            )

        return error_code(call) is None

    wait_until(assume, "the analyst role")
    keys = found["Credentials"]
    return boto3.Session(
        aws_access_key_id=keys["AccessKeyId"],
        aws_secret_access_key=keys["SecretAccessKey"],
        aws_session_token=keys["SessionToken"],
        region_name=REGION,
    )


def check_access_point(analyst, bucket: str, access_point: str, files: dict[str, bytes]) -> None:
    s3 = analyst.client("s3")
    curated = next(key for key in files if key.startswith("curated/"))
    # First prove that the analyst can read at all. Without this, the refusals below
    # would also "pass" if the role were simply broken.
    wait_until(
        lambda: error_code(lambda: read(s3, access_point, curated)) is None,
        "the analyst's access to curated/",
    )
    expect(
        read(s3, access_point, curated) == files[curated],
        "the analyst reads curated/ through the access point",
    )
    expect(
        error_code(lambda: read(s3, access_point, RAW_KEY)) == "AccessDenied",
        "the analyst cannot read raw/ through the access point",
    )
    expect(
        error_code(lambda: read(s3, bucket, curated)) == "AccessDenied",
        "the analyst cannot go around the access point, even for curated/",
    )


def check_https_only(analyst, bucket: str) -> None:
    # The same signed request twice. Only the protocol differs, so only that can be the reason.
    # It uses the analyst's 15-minute credentials because HTTP is not encrypted.
    https = analyst.client("s3")
    http = analyst.client("s3", use_ssl=False, config=Config(retries={"total_max_attempts": 1}))
    wait_until(
        lambda: error_code(lambda: https.get_bucket_location(Bucket=bucket)) is None,
        "the analyst's HTTPS request",
    )
    expect(
        error_code(lambda: http.get_bucket_location(Bucket=bucket)) == "AccessDenied",
        "a request that works over HTTPS is refused over HTTP",
    )


def check_events(s3, bucket: str, queue_url: str, body: bytes) -> None:
    sqs = boto3.client("sqs", region_name=REGION)
    key = "raw/arrivals/new.parquet"

    def arrived() -> bool:
        # Upload on every try: a new notification setup can miss the first events.
        s3.put_object(Bucket=bucket, Key=key, Body=body)
        reply = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=10)
        records = [
            record
            for message in reply.get("Messages", [])
            for record in json.loads(message["Body"]).get("Records", [])
        ]
        return any(record["s3"]["object"]["key"] == key for record in records)

    wait_until(arrived, "the S3 event", timeout=240, interval=0)
    expect(True, "a new file in raw/ sent an event to the SQS queue")


def check_replication(s3, bucket: str, replica: str, files: dict[str, bytes]) -> None:
    curated = [key for key in files if key.startswith("curated/")]

    def status(key: str) -> str | None:
        return s3.head_object(Bucket=bucket, Key=key).get("ReplicationStatus")

    def finished() -> bool:
        states = {status(key) for key in curated}
        if "FAILED" in states:
            raise SystemExit("FAILED: S3 reported a failed replication")
        return states <= {"COMPLETED", "COMPLETE"}

    wait_until(finished, "replication", timeout=900, interval=10)
    expect(
        all(read(s3, replica, key) == files[key] for key in curated),
        f"all {len(curated)} curated files were copied to the replica unchanged",
    )
    found = s3.list_objects_v2(Bucket=replica)
    expect(
        {item["Key"] for item in found["Contents"]} == set(curated),
        "the replica holds curated/ only, not raw/",
    )


def check_lifecycle(s3, bucket: str) -> None:
    # Transitions take 30 days or more, so this can only check what AWS has stored.
    rules = s3.get_bucket_lifecycle_configuration(Bucket=bucket)["Rules"]
    raw = next(rule for rule in rules if rule["ID"] == "age-out-raw-data")
    steps = sorted((step["Days"], step["StorageClass"]) for step in raw["Transitions"])
    expect(
        steps == [(30, "STANDARD_IA"), (90, "GLACIER_IR")] and raw["Expiration"]["Days"] == 365,
        "lifecycle is configured: IA at 30 days, Glacier IR at 90, deleted at 365 (not waited for)",
    )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    lake = out["lake_bucket"]
    s3 = boto3.client("s3", region_name=REGION)

    files = upload(s3, lake)
    check_encryption(s3, lake, out["kms_key_arn"])
    check_byte_range(s3, lake)
    check_versioning(s3, lake, files[RAW_KEY])
    analyst = analyst_session(out["analyst_role_arn"])
    check_access_point(analyst, lake, out["access_point_arn"], files)
    check_https_only(analyst, lake)
    check_events(s3, lake, out["queue_url"], files[RAW_KEY])
    check_replication(s3, lake, out["replica_bucket"], files)
    check_lifecycle(s3, lake)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
