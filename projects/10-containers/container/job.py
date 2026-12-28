"""The program inside the container: clean CSV files with orders, then stop.

    python job.py incoming/orders/may.csv                 the files named here
    python job.py --manifest batch/files.json             one file of a list, chosen by AWS Batch

The cleaning itself is clean_orders.py from project 09, unchanged. The exit code says what happened,
because that is all ECS and Batch can see: 0 is success, 65 is a file that will never work, and
anything else is a problem that may be gone on the next attempt.
"""

import argparse
import json
import os
import sys
from pathlib import PurePosixPath

import boto3
from clean_orders import BadFile, clean, to_csv, to_parquet

BAD_FILE = 65  # EX_DATAERR, the traditional exit code for unusable input


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("keys", nargs="*", help="files in the bucket")
    parser.add_argument("--manifest", help="a JSON list of files; the array index picks one")
    parser.add_argument("--fail-attempts", type=int, default=0, help="for testing retries")
    options = parser.parse_args(arguments)

    attempt = int(os.environ.get("AWS_BATCH_JOB_ATTEMPT", "1"))
    if attempt <= options.fail_attempts:
        print(f"attempt {attempt} fails on purpose")
        return 1

    bucket, s3 = os.environ["BUCKET"], boto3.client("s3")
    keys = options.keys
    if options.manifest:
        files = json.loads(s3.get_object(Bucket=bucket, Key=options.manifest)["Body"].read())
        keys = [files[int(os.environ["AWS_BATCH_JOB_ARRAY_INDEX"])]]
    if not keys:
        parser.error("name a file or use --manifest")

    failed = False
    for key in keys:
        try:
            print(json.dumps({**process(s3, bucket, key), "user_id": os.getuid()}))
        except BadFile as error:
            failed = True
            print(json.dumps({"file": key, "error": str(error)}))
    return BAD_FILE if failed else 0


def process(s3, bucket: str, key: str) -> dict:
    """Clean one file. A second run overwrites the same results, so repeating it is safe."""
    source, _, name = key.partition("/")
    if source != "incoming" or not name.endswith(".csv"):
        raise ValueError(f"not a CSV file in incoming/: {key}")
    result = clean(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    curated = f"curated/{PurePosixPath(name).with_suffix('.parquet')}"
    s3.put_object(Bucket=bucket, Key=curated, Body=to_parquet(result.rows))
    if result.rejected:
        s3.put_object(Bucket=bucket, Key=f"rejected/{name}", Body=to_csv(result.rejected))
    else:
        s3.delete_object(Bucket=bucket, Key=f"rejected/{name}")
    return {"file": key, "good": len(result.rows), "bad": len(result.rejected)}


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
