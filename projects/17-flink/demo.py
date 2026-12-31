"""Count orders per minute while they arrive, late ones included: make demo P=17"""

import json
import time
from pathlib import Path

import boto3

from labs_common.checks import expect, terraform_outputs, wait_until

REGION = "us-east-1"
DAY = "2026-01-01"  # any day will do: Flink goes by the time in the order, not by the clock


class Lab:
    def __init__(self, out: dict):
        self.application, self.log_group = out["application"], out["log_group"]
        self.orders, self.results = out["orders"], out["results"]
        self.kinesis = boto3.client("kinesis", region_name=REGION)
        self.flink = boto3.client("kinesisanalyticsv2", region_name=REGION)
        self.logs = boto3.client("logs", region_name=REGION)
        self.rows: list[dict] = []
        self.iterator = None
        self.markers = 0

    # --- the application

    def status(self) -> str:
        reply = self.flink.describe_application(ApplicationName=self.application)
        return reply["ApplicationDetail"]["ApplicationStatus"]

    def reach(self, wanted: str) -> None:
        start = time.monotonic()

        def reached() -> bool:
            status = self.status()
            if status not in (wanted, "STARTING", "STOPPING"):
                raise RuntimeError(f"the application is {status}\n{self.errors()}")
            return status == wanted

        wait_until(reached, f"the application to be {wanted}", timeout=900, interval=5)
        print(f"    {wanted} after {time.monotonic() - start:.0f} seconds")

    def start(self, restore: str) -> None:
        self.flink.start_application(
            ApplicationName=self.application,
            RunConfiguration={
                "ApplicationRestoreConfiguration": {"ApplicationRestoreType": restore}
            },
        )
        self.reach("RUNNING")

    def stop(self) -> None:
        """Without Force, Flink first saves its state in a snapshot."""
        self.flink.stop_application(ApplicationName=self.application)
        self.reach("READY")

    def errors(self) -> str:
        found = self.logs.filter_log_events(
            logGroupName=self.log_group, filterPattern='{ $.messageType = "ERROR" }', limit=5
        )
        return "\n".join(event["message"][:1500] for event in found["events"])

    # --- the streams

    def send(self, order_id: str, category: str, at: str | None, cents: int = 100) -> None:
        order = {"order_id": order_id, "category": category, "cents": cents}
        if at:
            order["ordered_at"] = f"{DAY}T{at}Z"
        self.send_raw(json.dumps(order).encode())

    def send_raw(self, data: bytes) -> None:
        # All orders have the same key, but the stream has only one shard anyway
        self.kinesis.put_record(StreamName=self.orders, PartitionKey="orders", Data=data)

    def read(self) -> list[dict]:
        """Everything that Flink has written so far."""
        if self.iterator is None:
            shard = self.kinesis.list_shards(StreamName=self.results)["Shards"][0]["ShardId"]
            self.iterator = self.kinesis.get_shard_iterator(
                StreamName=self.results, ShardId=shard, ShardIteratorType="TRIM_HORIZON"
            )["ShardIterator"]
        reply = self.kinesis.get_records(ShardIterator=self.iterator)
        self.iterator = reply["NextShardIterator"]
        for record in reply["Records"]:
            row = json.loads(record["Data"])
            print(f"    Flink wrote: {describe(row)}")
            self.rows.append(row)
        return self.rows

    def ids(self, kind: str) -> list[str]:
        return [row["order_id"] for row in self.rows if row["kind"] == kind]

    def settle(self) -> None:
        """Wait until Flink has worked through everything sent so far.

        Flink reports an order without a time right away. When it reports this one, it has seen
        everything before it. Two seconds more, for the counts that are still on their way.
        """
        self.markers += 1
        marker = f"marker-{self.markers}"
        self.send(marker, "toys", None)

        def seen() -> bool:
            self.read()
            return marker in self.ids("no time")

        wait_until(seen, f"Flink to report {marker}", timeout=180, interval=1)
        time.sleep(3)
        self.read()

    def counts(self) -> dict[tuple[str, str], tuple[int, int]]:
        return counts(self.rows)


def describe(row: dict) -> str:
    if row["kind"] == "count":
        return f"{clock(row)} {row['category']}: {row['orders']} orders, {row['cents']} cents"
    return f"{row['kind']}: {row['order_id']}"


def clock(row: dict) -> str:
    return row["minute"][11:16]


def counts(rows: list[dict]) -> dict[tuple[str, str], tuple[int, int]]:
    """Orders and cents for each minute and category. A minute that comes twice counts once."""
    return {
        (clock(row), row["category"]): (row["orders"], row["cents"])
        for row in rows
        if row["kind"] == "count"
    }


def check_windows(lab: Lab) -> None:
    print("orders of 10:00 arrive, out of order, one of them twice, and one broken")
    lab.send("a1", "toys", "10:00:40")
    lab.send("a2", "toys", "10:00:05")
    lab.send("a3", "books", "10:00:20", cents=250)
    lab.send("a1", "toys", "10:00:40")
    lab.send_raw(b"this is not JSON")
    lab.settle()
    expect(not lab.counts(), "no result yet: more orders of 10:00 could follow")

    print("an order of 10:01:20 arrives, then a late one of 10:00:55")
    lab.send("b1", "toys", "10:01:20")
    lab.settle()
    lab.send("a4", "toys", "10:00:55")
    lab.settle()
    expect(not lab.counts(), "10:00 is still open, because Flink waits 30 seconds for late orders")

    print("an order of 10:01:35 arrives")
    lab.send("b2", "toys", "10:01:35")
    lab.settle()
    expect(
        lab.counts() == {("10:00", "toys"): (3, 300), ("10:00", "books"): (1, 250)},
        "10:00 is over: the late order counts, and the copy and the broken record do not",
    )


def check_too_late(lab: Lab) -> None:
    print("another order of 10:00 arrives, but 10:00 is over")
    lab.send("a5", "toys", "10:00:58", cents=999)
    lab.settle()
    expect(lab.ids("late") == ["a5"], "it is too late, and Flink reports it instead of losing it")
    expect(lab.counts()["10:00", "toys"] == (3, 300), "the result of 10:00 stays as it was")


def check_restart(lab: Lab) -> None:
    print("Flink stops in the middle of 10:01, and orders keep coming")
    lab.stop()
    lab.send("b1", "toys", "10:01:20")  # Flink saw the first copy before the stop
    lab.send("b3", "toys", "10:01:50")
    lab.send("c1", "toys", "10:02:10")
    before = len(lab.read())
    lab.start("RESTORE_FROM_LATEST_SNAPSHOT")
    lab.send("d1", "toys", "10:04:00")
    lab.settle()
    expect(
        lab.counts()["10:01", "toys"] == (3, 300),
        "10:01 has the orders from before and after the stop, and Flink still knew the copy",
    )
    minutes = [clock(row) for row in lab.rows[before:] if row["kind"] == "count"]
    expect(minutes == ["10:01", "10:02"], "Flink went on where it stopped: 10:00 is not repeated")


def check_total(lab: Lab) -> None:
    counted = sum(orders for orders, _ in lab.counts().values())
    # Sent: a1 to a5, b1 to b3, c1 and d1. d1 is in 10:04, which is still open.
    expect(
        (counted, len(lab.ids("late"))) == (8, 1),
        "of the 10 orders, 8 are counted, 1 is late, and 1 waits for its minute to end",
    )


def main() -> None:
    lab = Lab(terraform_outputs(Path(__file__).parent))
    print("starting the Flink application")
    lab.start("SKIP_RESTORE_FROM_SNAPSHOT")
    check_windows(lab)
    check_too_late(lab)
    check_restart(lab)
    check_total(lab)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
