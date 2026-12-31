"""A small producer and consumer for Kinesis, to see what the libraries KPL and KCL do for you."""

import hashlib
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

BATCH = 500  # the most records that PutRecords takes


def encode(event: dict) -> bytes:
    return json.dumps(event).encode()


# --- shards -------------------------------------------------------------------------------------


def position(key: str) -> int:
    """Kinesis turns a partition key into a number of 128 bits. Every shard owns a range of them."""
    return int.from_bytes(hashlib.md5(key.encode()).digest())


def open_shards(client, stream: str) -> list[dict]:
    """The shards that accept records, in the order of their ranges."""
    shards = [shard for shard in all_shards(client, stream) if is_open(shard)]
    return sorted(shards, key=lambda shard: int(shard["HashKeyRange"]["StartingHashKey"]))


def is_open(shard: dict) -> bool:
    return "EndingSequenceNumber" not in shard["SequenceNumberRange"]


def all_shards(client, stream: str) -> list[dict]:
    pages = client.get_paginator("list_shards").paginate(StreamName=stream)
    return [shard for page in pages for shard in page["Shards"]]


def shard_for(shards: list[dict], key: str) -> str:
    for shard in shards:
        limits = shard["HashKeyRange"]
        if int(limits["StartingHashKey"]) <= position(key) <= int(limits["EndingHashKey"]):
            return shard["ShardId"]
    raise LookupError(f"no shard for {key}")


# --- producer -----------------------------------------------------------------------------------


def send_in_order(client, stream: str, key: str, events: list[dict]) -> None:
    """One call for each event, which is slow. Batches do not promise to keep the order."""
    last = {}
    for event in events:
        reply = client.put_record(StreamName=stream, PartitionKey=key, Data=encode(event), **last)
        last = {"SequenceNumberForOrdering": reply["SequenceNumber"]}


def send(client, stream: str, records: list[tuple[str, bytes]], attempts: int = 8) -> int:
    """Send (key, data) in batches, and send again what was refused. Returns the number of retries.

    PutRecords succeeds even if some records failed, so the answer has to be checked.
    """
    retried = 0
    for start in range(0, len(records), BATCH):
        waiting = records[start : start + BATCH]
        for attempt in range(attempts):
            results = _put(client, stream, waiting)
            waiting = [
                record
                for record, result in zip(waiting, results, strict=True)
                if "ErrorCode" in result
            ]
            if not waiting:
                break
            retried += len(waiting)
            time.sleep(min(0.1 * 2**attempt, 5))
        else:
            raise RuntimeError(f"{len(waiting)} records were still refused")
    return retried


def _put(client, stream: str, records: list[tuple[str, bytes]]) -> list[dict]:
    """Send one batch. Returns a result for each record: its shard, or an ErrorCode."""
    entries = [{"PartitionKey": key, "Data": data} for key, data in records]
    return client.put_records(StreamName=stream, Records=entries)["Records"]


@dataclass(frozen=True)
class Load:
    accepted: list[str]  # the event_id of each
    refused: list[float]  # the share that was refused, for every second
    shards: dict[str, int]  # how many events each shard took

    def refused_at_the_end(self, seconds: int) -> float:
        last = self.refused[-seconds:]
        return sum(last) / len(last)


def press(
    client,
    stream: str,
    name: str,
    keys: list[str],
    per_second: int,
    seconds: int,
    after_refusal: int | None = None,
    ticks: int = 4,
) -> Load:
    """Send at a steady rate, spread evenly over the keys, and do not repeat what is refused.

    With after_refusal, stop that many seconds after the first refusal. A shard accepts too much
    for a while, using capacity that it saved up before. Only then does it keep to its limit.
    """
    size = per_second // ticks

    def one(tick: int) -> list[tuple[str, str | None]]:
        """Send the events of one tick. Returns for each its id, and its shard or None."""
        numbers = range(tick * size, (tick + 1) * size)
        ids = [f"{name}-{n}" for n in numbers]
        batch = [
            (keys[n % len(keys)], encode({"event_id": event_id, "customer_id": name}))
            for n, event_id in zip(numbers, ids, strict=True)
        ]
        results = _put(client, stream, batch)
        return [(event_id, r.get("ShardId")) for event_id, r in zip(ids, results, strict=True)]

    start, first, replies = time.monotonic(), None, []
    with ThreadPoolExecutor(max_workers=16) as pool:
        for second in range(seconds):
            for tick in range(second * ticks, (second + 1) * ticks):
                time.sleep(max(0, start + tick / ticks - time.monotonic()))
                replies.append(pool.submit(one, tick))
            if first is None and any(
                shard is None for reply in replies if reply.done() for _, shard in reply.result()
            ):
                first = second
            if None not in (first, after_refusal) and second >= first + after_refusal:
                break
    sent = [
        [event for reply in replies[at : at + ticks] for event in reply.result()]
        for at in range(0, len(replies), ticks)
    ]
    return Load(
        accepted=[event_id for second in sent for event_id, shard in second if shard],
        refused=[sum(shard is None for _, shard in second) / len(second) for second in sent],
        shards=dict(Counter(shard for second in sent for _, shard in second if shard)),
    )


# --- consumer -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    shard: str
    key: str
    data: bytes

    @property
    def event(self) -> dict | None:
        """The event, or None if this is not one. One bad record must not stop the consumer."""
        try:
            event = json.loads(self.data)
        except ValueError:
            return None
        return event if isinstance(event, dict) and "event_id" in event else None


def parents_first(shards: list[dict]) -> list[dict]:
    """After a split, the older events are in the parent. Reading it first keeps the order."""
    waiting = {shard["ShardId"]: shard for shard in shards}
    done = []
    while waiting:
        ready = [
            shard
            for shard in waiting.values()
            if shard.get("ParentShardId") not in waiting
            and shard.get("AdjacentParentShardId") not in waiting
        ]
        done += ready
        for shard in ready:
            del waiting[shard["ShardId"]]
    return done


def read_all(client, stream: str) -> list[Record]:
    """Read everything that the stream still holds. Reading does not remove anything."""
    return [
        record
        for shard in parents_first(all_shards(client, stream))
        for record in _read(client, stream, shard["ShardId"])
    ]


def _read(client, stream: str, shard: str) -> list[Record]:
    iterator = client.get_shard_iterator(
        StreamName=stream, ShardId=shard, ShardIteratorType="TRIM_HORIZON"
    )["ShardIterator"]
    found = []
    while iterator:  # a closed shard ends with no iterator
        reply = client.get_records(ShardIterator=iterator, Limit=10_000)
        found += [Record(shard, r["PartitionKey"], r["Data"]) for r in reply["Records"]]
        if not reply["Records"] and reply.get("MillisBehindLatest", 0) == 0:
            break  # an open shard never ends, but there is nothing more right now
        iterator = reply.get("NextShardIterator")
        time.sleep(0.5)  # a shard allows 5 reads per second, for all its consumers together
    return found


def unique(events: list[dict]) -> list[dict]:
    """Drop events that came before. The producer gives every event an id, so this is possible."""
    seen: dict[str, dict] = {}
    for event in events:
        seen.setdefault(event["event_id"], event)
    return list(seen.values())
