"""Send good, messy and broken files through the pipeline on AWS: make demo P=09"""

import base64
import csv
import io
import json
import re
from pathlib import Path
from urllib.parse import quote_plus

import boto3
import pyarrow.parquet as pq

from labs_common import order_files as sample
from labs_common import store as store_module
from labs_common.checks import expect, terraform_outputs, wait_until

REGION = "us-east-1"
FILES = 24
ROUNDS = 2_000_000
USD_PER_GB_SECOND = 0.0000133334  # Lambda on ARM in us-east-1


class Pipeline:
    def __init__(self, out: dict):
        self.bucket, self.name = out["bucket"], out["function"]
        self.s3 = boto3.client("s3", region_name=REGION)
        self.functions = boto3.client("lambda", region_name=REGION)
        self.done = boto3.resource("dynamodb", region_name=REGION).Table(out["done_table"])

    def upload(self, key: str, body: bytes) -> str:
        return self.s3.put_object(Bucket=self.bucket, Key=key, Body=body)["ETag"]

    def read(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def rows(self, key: str) -> list[dict]:
        return pq.read_table(io.BytesIO(self.read(key))).to_pylist()

    def keys(self, prefix: str) -> set[str]:
        found = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=prefix)
        return {item["Key"] for item in found.get("Contents", [])}

    def finished(self, key: str, etag: str) -> dict | None:
        """The function's own note about a file, once it is about this content."""
        item = self.done.get_item(Key={"file": key}, ConsistentRead=True).get("Item", {})
        return item if item.get("fingerprint") == etag else None


def invoke(client, name: str, event: dict) -> dict:
    """Call a function, wait for its answer, and read the last lines of its log."""
    reply = client.invoke(FunctionName=name, LogType="Tail", Payload=json.dumps(event).encode())
    log = base64.b64decode(reply["LogResult"]).decode()
    billed = re.search(r"Billed Duration: (\d+) ms", log)
    return {
        "failed": "FunctionError" in reply,
        "answer": json.loads(reply["Payload"].read()),
        "billed_ms": int(billed[1]) if billed else None,
    }


def check_first_file(pipe: Pipeline) -> None:
    key, body = sample.MESSY_KEY, sample.messy_file()

    def processed() -> dict | None:
        # Upload on every try: a new notification can miss the first events.
        return pipe.finished(key, pipe.upload(key, body))

    note = wait_until(processed, "the first file to be processed", timeout=180, interval=5)
    good = [wanted for _, wanted in sample.MESSY if isinstance(wanted, tuple)]
    bad = [wanted for _, wanted in sample.MESSY if isinstance(wanted, str)]
    expect(
        (note["good"], note["bad"]) == (len(good), len(bad)),
        f"an uploaded file starts the function: {len(good)} good rows and {len(bad)} bad ones",
    )
    rows = pipe.rows("curated/orders/late orders+fixes.parquet")
    expect(
        [(r["status"], str(r["ordered_at"]), r["total_cents"]) for r in rows] == good,
        "the good rows are in a Parquet file, cleaned and with times in UTC",
    )
    text = pipe.read("rejected/orders/late orders+fixes.csv").decode()
    rejected = list(csv.DictReader(io.StringIO(text)))
    expect([r["reason"] for r in rejected] == bad, "every bad row is set aside with its reason")
    for row in rejected[:3]:
        print(f"    line {row['line']}: {row['reason']}")


def check_repeated_event(pipe: Pipeline) -> None:
    key = sample.MESSY_KEY
    s3 = {"bucket": {"name": pipe.bucket}, "object": {"key": quote_plus(key, safe="/")}}
    result = invoke(pipe.functions, pipe.name, {"Records": [{"s3": s3}]})
    expect(
        result["answer"] == [{"file": key, "skipped": True}],
        "the same event a second time is recognized and skipped",
    )


def check_many_files(pipe: Pipeline) -> None:
    orders = store_module.generate(orders=2_000).orders
    files = sample.split(orders, FILES)
    tags = {key: pipe.upload(key, body) for key, body in files.items()}
    wait_until(
        lambda: all(pipe.finished(key, tag) for key, tag in tags.items()),
        "all files to be processed",
        timeout=400,
    )
    rows = [
        row
        for key in sorted(files)
        for row in pipe.rows(key.replace("incoming/", "curated/").replace(".csv", ".parquet"))
    ]
    expect(
        rows == orders.to_dict("records"),
        f"{len(files)} files at once: all {len(rows):,} orders arrived, each exactly once",
    )
    limit = pipe.functions.get_account_settings()["AccountLimit"]["ConcurrentExecutions"]
    logs = boto3.client("logs", region_name=REGION)
    streams = logs.describe_log_streams(logGroupName=f"/aws/lambda/{pipe.name}")["logStreams"]
    # Not a check: AWS decides how many environments it starts.
    print(
        f"    Lambda used {len(streams)} environments so far; this account may run {limit} at once"
    )


def check_memory(pipe: Pipeline, bench: dict[str, str]) -> None:
    results = {}
    for size in ("small", "large"):
        invoke(pipe.functions, bench[size], {"rounds": 1})  # start the environment first
        results[size] = invoke(pipe.functions, bench[size], {"rounds": ROUNDS})
    small, large = results["small"], results["large"]
    expect(
        small["answer"]["digest"] == large["answer"]["digest"],
        "with 512 MB and with 1,769 MB, a calculation gives the same answer",
    )
    expect(
        large["answer"]["seconds"] * 2 < small["answer"]["seconds"],
        f"but takes {small['answer']['seconds']:.2f} and {large['answer']['seconds']:.2f} seconds:"
        " more memory also means more processor",
    )
    for result, memory in ((small, 512), (large, 1769)):
        cost = result["billed_ms"] / 1000 * memory / 1024 * USD_PER_GB_SECOND
        print(
            f"    {memory:>5} MB: billed {result['billed_ms']:,} ms, ${cost * 1e6:.0f} per million"
        )


def check_timeout(pipe: Pipeline, name: str) -> None:
    result = invoke(pipe.functions, name, {"rounds": ROUNDS * 100})
    text = result["answer"].get("errorMessage", "")
    expect(
        result["failed"] and "timed out after 1.00 seconds" in text,
        "a function that needs longer than its timeout is stopped",
    )


def check_broken_file(pipe: Pipeline, queue: str) -> None:
    """The file was uploaded early on, because Lambda takes minutes to give up on it."""
    sqs = boto3.client("sqs", region_name=REGION)

    def message() -> dict | None:
        reply = sqs.receive_message(QueueUrl=queue, WaitTimeSeconds=10)
        return next((json.loads(m["Body"]) for m in reply.get("Messages", [])), None)

    print("waiting for Lambda to give up on the broken file, which takes about 3 minutes")
    failure = wait_until(message, "the failed event", timeout=600, interval=0)
    context = failure["requestContext"]
    expect(
        (context["approximateInvokeCount"], context["condition"]) == (3, "RetriesExhausted"),
        "a broken file is tried 3 times, and then the event goes to the queue",
    )
    key = failure["requestPayload"]["Records"][0]["s3"]["object"]["key"]
    problem = failure["responsePayload"]
    expect(
        key == sample.BROKEN_KEY and problem["errorType"] == "BadFile",
        "the event in the queue names the file and the error",
    )
    print(f"    {problem['errorMessage'][:150]}")
    expect(
        not pipe.keys("curated/orders/broken") and not pipe.keys("rejected/orders/broken"),
        "the broken file left no half-finished results",
    )
    tag = pipe.upload(sample.BROKEN_KEY, sample.BROKEN.replace(b";", b","))
    note = wait_until(lambda: pipe.finished(sample.BROKEN_KEY, tag), "the corrected file")
    expect((note["good"], note["bad"]) == (1, 0), "the corrected file under the same name works")


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    pipe = Pipeline(out)
    check_first_file(pipe)  # also proves that events arrive, so the next upload is not missed
    pipe.upload(sample.BROKEN_KEY, sample.BROKEN)
    check_repeated_event(pipe)
    check_many_files(pipe)
    check_memory(pipe, out["bench"])
    check_timeout(pipe, out["bench"]["hurried"])
    check_broken_file(pipe, out["failed_queue_url"])
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
