"""Overload a shard, split it, and lose nothing: make demo P=16"""

import base64
import io
from pathlib import Path

import boto3
import pyarrow.parquet as pq
import stream as kinesis
from botocore.config import Config

from labs_common.checks import expect, terraform_outputs, wait_until

REGION = "us-east-1"
QUIET = ["customer-4", "customer-10", "customer-13", "customer-2"]
BUSY = ["customer-7", "customer-9"]  # by bad luck, both belong to the first shard
PER_SECOND = 1_600  # a shard accepts 1,000 records a second, so two shards have room for this
PATIENCE = 180  # seconds until a shard has to refuse something
WINDOW = 10  # seconds to go on after that
SALTS = 64
BAD = b"this is not JSON"


class Lab:
    def __init__(self, out: dict):
        self.stream, self.bucket = out["stream"], out["bucket"]
        self.kinesis = boto3.client(
            "kinesis",
            region_name=REGION,
            config=Config(max_pool_connections=20, retries={"max_attempts": 10}),
        )
        self.s3 = boto3.client("s3", region_name=REGION)
        self.accepted: list[str] = []

    def press(self, name: str, keys: list[str], seconds: int | None = None) -> kinesis.Load:
        """Send for some seconds, or without them until Kinesis has refused events for a while."""
        load = kinesis.press(
            self.kinesis,
            self.stream,
            name,
            keys,
            PER_SECOND,
            seconds or PATIENCE,
            after_refusal=None if seconds else WINDOW,
        )
        self.accepted += load.accepted
        print(
            f"    {load.seconds} seconds: {len(load.accepted):,} accepted, {load.refused:,} refused"
        )
        return load

    def split(self, at: str) -> None:
        """Split a shard, so that this key and all behind it move to a shard of their own."""
        shards = kinesis.open_shards(self.kinesis, self.stream)
        self.kinesis.split_shard(
            StreamName=self.stream,
            ShardToSplit=kinesis.shard_for(shards, at),
            NewStartingHashKey=str(kinesis.position(at)),
        )

        def ready() -> bool:
            summary = self.kinesis.describe_stream_summary(StreamName=self.stream)
            return summary["StreamDescriptionSummary"]["StreamStatus"] == "ACTIVE"

        wait_until(ready, "the split", timeout=300)

    def files(self, prefix: str) -> list[bytes]:
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        return [
            self.s3.get_object(Bucket=self.bucket, Key=item["Key"])["Body"].read()
            for page in pages
            for item in page.get("Contents", [])
        ]


def orders(customer: str, numbers: range) -> list[dict]:
    return [{"event_id": f"{customer}/{n}", "customer_id": customer, "number": n} for n in numbers]


def of_customer(records: list[kinesis.Record], customer: str) -> list[dict]:
    """The events of one customer as they were read, without duplicates."""
    return kinesis.unique([r.event for r in records if r.key == customer and r.event])


def check_order(lab: Lab) -> None:
    print("four customers send ten events each, and one event arrives twice")
    for customer in QUIET:
        kinesis.send_in_order(lab.kinesis, lab.stream, customer, orders(customer, range(10)))
    # The answer got lost on the way, so the producer cannot know, and sends the event again.
    again = orders(QUIET[0], range(9, 10))
    kinesis.send_in_order(lab.kinesis, lab.stream, QUIET[0], again)

    records = kinesis.read_all(lab.kinesis, lab.stream)
    shards = {customer: {r.shard for r in records if r.key == customer} for customer in QUIET}
    expect(
        all(len(found) == 1 for found in shards.values()) and len(set.union(*shards.values())) == 2,
        "each customer has one shard, and both shards are in use",
    )
    expect(len(records) == 41, "Kinesis keeps both copies of the event that was sent twice")
    expect(
        all(of_customer(records, c) == orders(c, range(10)) for c in QUIET),
        "every customer's events are in order, and the consumer drops the copy by its id",
    )


def check_hot_shard(lab: Lab) -> None:
    print(f"two busy customers send {PER_SECOND:,} events a second, to the same shard")
    shards = kinesis.open_shards(lab.kinesis, lab.stream)
    same = {kinesis.shard_for(shards, key) for key in BUSY}
    before = lab.press("two-before", BUSY)
    expect(
        len(same) == 1 and before.share_refused > 0.15,
        f"in the end {before.share_refused:.0%} are refused, and the other shard has nothing to do",
    )
    lab.split(at=max(BUSY, key=kinesis.position))
    after = lab.press("two-after", BUSY, before.seconds)
    expect(
        after.share_refused < 0.05,
        f"with the shard split between them, {after.share_refused:.0%} are refused",
    )


def check_hot_key(lab: Lab) -> None:
    print("now a single customer sends as much as both did together")
    before = lab.press("one-key", BUSY[:1])
    expect(
        before.share_refused > 0.15,
        f"in the end {before.share_refused:.0%} are refused: one key is one shard, always",
    )
    salted = [f"{BUSY[0]}#{n}" for n in range(SALTS)]
    after = lab.press("salted", salted, before.seconds)
    expect(
        after.share_refused < 0.05,
        f"with {SALTS} keys, {after.share_refused:.0%} are refused, but the order is lost",
    )


def check_after_split(lab: Lab) -> None:
    print("the quiet customers go on, and one record is broken")
    for customer in QUIET:
        kinesis.send_in_order(lab.kinesis, lab.stream, customer, orders(customer, range(10, 20)))
    copy = orders(QUIET[0], range(19, 20))
    kinesis.send_in_order(lab.kinesis, lab.stream, QUIET[0], copy)
    kinesis.send(lab.kinesis, lab.stream, [(QUIET[0], BAD)])

    records = kinesis.read_all(lab.kinesis, lab.stream)
    moved = [c for c in QUIET if len({r.shard for r in records if r.key == c}) == 2]
    expect(
        bool(moved) and all(of_customer(records, c) == orders(c, range(20)) for c in QUIET),
        "events before and after the split are in order, because the old shard is read first",
    )
    names = {r.event["event_id"] for r in records if r.event and "/" not in r.event["event_id"]}
    expect(
        names == set(lab.accepted),
        f"all {len(names):,} accepted events are in the stream, and none of the refused",
    )
    expect(
        [r.data for r in records if r.event is None] == [BAD],
        "the broken record is set aside, and the consumer goes on",
    )


def check_firehose(lab: Lab) -> None:
    print("Firehose has been reading the same stream")
    wanted = sorted(e["event_id"] for c in QUIET for e in orders(c, range(10, 20)))
    wanted = sorted([*wanted, f"{QUIET[0]}/19"])

    def delivered() -> list[str]:
        """The late events that arrived. Firehose may have missed the first ones."""
        rows = [
            row
            for body in lab.files("events/")
            for row in pq.read_table(io.BytesIO(body)).to_pylist()
        ]
        return sorted(
            row["event_id"] for row in rows if "/" in row["event_id"] and row["number"] >= 10
        )

    wait_until(lambda: set(delivered()) == set(wanted), "the files", timeout=600, interval=10)
    found = delivered()
    expect(set(found) == set(wanted), "the events are in S3 as Parquet, without any code of ours")
    expect(
        found.count(f"{QUIET[0]}/19") >= 2, "the event that was sent twice is there twice as well"
    )

    def broken() -> bool:
        return any(base64.b64encode(BAD) in body for body in lab.files("errors/"))

    wait_until(broken, "the broken record", timeout=300, interval=10)
    expect(True, "the broken record is in the folder for errors, and did not stop the rest")


def main() -> None:
    lab = Lab(terraform_outputs(Path(__file__).parent))
    check_order(lab)
    check_hot_shard(lab)
    check_hot_key(lab)
    check_after_split(lab)
    check_firehose(lab)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
