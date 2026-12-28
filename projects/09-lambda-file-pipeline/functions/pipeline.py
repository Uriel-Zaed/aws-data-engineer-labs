"""The Lambda function: S3 calls it for every CSV file that arrives in incoming/.

    incoming/orders/may.csv  ->  curated/orders/may.parquet    the good rows
                             ->  rejected/orders/may.csv       the bad rows, if there are any

S3 can send the same event twice, and Lambda repeats a run that failed. Both are safe: a repeated
run writes the same files again, and a table remembers which content was finished last.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import PurePosixPath
from urllib.parse import unquote_plus

import boto3
from clean_orders import clean, to_csv, to_parquet

# Created once for each environment and then reused by all the runs in it.
s3 = boto3.client("s3")
done = boto3.resource("dynamodb").Table(os.environ["DONE_TABLE"])


def handler(event: dict, _context: object) -> list[dict]:
    results = []
    for record in event["Records"]:
        bucket = record["s3"]["bucket"]["name"]
        # Names are encoded in events: "late orders.csv" arrives as "late+orders.csv".
        results.append(process(bucket, unquote_plus(record["s3"]["object"]["key"])))
        print(json.dumps(results[-1]))
    return results


def outputs(key: str) -> tuple[str, str]:
    """Where the results of a file go. Never incoming/, or the function would call itself."""
    source, _, name = key.partition("/")
    if source != "incoming" or not name.endswith(".csv"):
        raise ValueError(f"not a CSV file in incoming/: {key}")
    return f"curated/{PurePosixPath(name).with_suffix('.parquet')}", f"rejected/{name}"


def process(bucket: str, key: str) -> dict:
    curated, rejected = outputs(key)
    # Reads whatever is there now, which can be newer than the version the event is about.
    source = s3.get_object(Bucket=bucket, Key=key)
    fingerprint = source["ETag"]
    last = done.get_item(Key={"file": key}, ConsistentRead=True).get("Item", {})
    if last.get("fingerprint") == fingerprint:
        return {"file": key, "skipped": True}

    result = clean(source["Body"].read())
    s3.put_object(Bucket=bucket, Key=curated, Body=to_parquet(result.rows))
    if result.rejected:
        s3.put_object(Bucket=bucket, Key=rejected, Body=to_csv(result.rejected))
    else:
        s3.delete_object(Bucket=bucket, Key=rejected)  # left by an earlier version of the file
    summary = {"file": key, "good": len(result.rows), "bad": len(result.rejected)}

    # Last, so that a run that dies halfway is not remembered as finished.
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    done.put_item(Item={**summary, "fingerprint": fingerprint, "finished_at": now})
    return {**summary, "skipped": False}
