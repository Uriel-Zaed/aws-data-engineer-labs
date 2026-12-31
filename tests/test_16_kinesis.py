import boto3
import pytest
import stream as kinesis
from moto import mock_aws

NAME = "events"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    with mock_aws():
        client = boto3.client("kinesis", region_name="us-east-1")
        client.create_stream(StreamName=NAME, ShardCount=2)
        yield client


class Busy:
    """A stream that refuses every second record of a batch, a given number of times."""

    def __init__(self, times: int):
        self.times, self.taken = times, []

    def put_records(self, StreamName, Records):  # noqa: N803
        results = []
        for n, record in enumerate(Records):
            if self.times and n % 2:
                results.append({"ErrorCode": "ProvisionedThroughputExceededException"})
            else:
                results.append({"SequenceNumber": "1", "ShardId": "s"})
                self.taken.append(record["Data"])
        self.times = max(0, self.times - 1)
        return {"Records": results}


def events(customer: str, numbers: range) -> list[dict]:
    return [{"event_id": f"{customer}-{n}", "customer_id": customer, "number": n} for n in numbers]


def test_our_position_agrees_with_kinesis(client):
    shards = kinesis.open_shards(client, NAME)
    for n in range(20):
        reply = client.put_record(StreamName=NAME, PartitionKey=f"customer-{n}", Data=b"x")
        assert kinesis.shard_for(shards, f"customer-{n}") == reply["ShardId"]


def test_events_of_a_customer_stay_in_order(client):
    for customer in ("a", "b", "c"):
        kinesis.send_in_order(client, NAME, customer, events(customer, range(10)))
    found = [record.event for record in kinesis.read_all(client, NAME)]
    for customer in ("a", "b", "c"):
        own = [e["number"] for e in found if e["customer_id"] == customer]
        assert own == list(range(10))


class Split:
    """A stream whose only shard was split. moto cannot do this: it still writes to the parent."""

    shards = {"child": range(5, 10), "parent": range(5)}

    def get_paginator(self, name):
        closed = {"StartingSequenceNumber": "1", "EndingSequenceNumber": "2"}
        child = {"ShardId": "child", "ParentShardId": "parent"}
        return self.Pages([child, {"ShardId": "parent", "SequenceNumberRange": closed}])

    class Pages:
        def __init__(self, shards):
            self.shards = shards

        def paginate(self, StreamName):  # noqa: N803
            return [{"Shards": self.shards[:1]}, {"Shards": self.shards[1:]}]

    def get_shard_iterator(self, StreamName, ShardId, ShardIteratorType):  # noqa: N803
        return {"ShardIterator": f"{ShardId} 0"}

    def get_records(self, ShardIterator, Limit):  # noqa: N803
        shard, start = ShardIterator.split()
        waiting = events("a", self.shards[shard])[int(start) :]
        found = [{"PartitionKey": "a", "Data": kinesis.encode(e)} for e in waiting[:2]]
        reply = {"Records": found, "MillisBehindLatest": 1000 if len(waiting) > 2 else 0}
        if shard == "child" or len(waiting) > 2:  # a closed shard has an end
            reply["NextShardIterator"] = f"{shard} {int(start) + len(found)}"
        return reply


def test_order_survives_a_split(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    records = kinesis.read_all(Split(), NAME)
    assert [record.event["number"] for record in records] == list(range(10))
    assert [record.shard for record in records] == ["parent"] * 5 + ["child"] * 5


def test_parents_come_first_even_if_listed_last():
    shards = [
        {"ShardId": "grandchild", "ParentShardId": "child", "AdjacentParentShardId": "other"},
        {"ShardId": "child", "ParentShardId": "parent"},
        {"ShardId": "other", "ParentShardId": "expired-long-ago"},
        {"ShardId": "parent"},
    ]
    order = [shard["ShardId"] for shard in kinesis.parents_first(shards)]
    assert order.index("parent") < order.index("child") < order.index("grandchild")
    assert order.index("other") < order.index("grandchild")


def test_only_refused_records_are_sent_again(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    busy = Busy(times=2)
    records = [("k", str(n).encode()) for n in range(1_200)]
    assert kinesis.send(busy, NAME, records) == 250 + 125
    assert sorted(busy.taken) == sorted(data for _, data in records)


def test_sending_gives_up_in_the_end(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="still refused"):
        kinesis.send(
            Busy(times=99), NAME, [("k", b"1"), ("k", b"2"), ("k", b"3")] * 200, attempts=3
        )


def test_press_counts_what_was_refused(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    load = kinesis.press(Busy(times=99), NAME, "x", ["a", "b"], per_second=400, seconds=2)
    assert (len(load.accepted), load.refused, load.shards) == (400, [0.5, 0.5], {"s": 400})
    assert len(set(load.accepted)) == 400


class Saved(Busy):
    """A stream that accepts everything at first, and later refuses half of each batch."""

    def put_records(self, StreamName, Records):  # noqa: N803
        self.times += 1
        half = len(Records) // 2 if self.times > 8 else len(Records)
        good = {"SequenceNumber": "1", "ShardId": "s"}
        return {"Records": [good if n < half else {"ErrorCode": "x"} for n in range(len(Records))]}


def test_press_goes_on_until_the_shard_has_refused_for_a_while():
    """This one needs real time: 8 ticks of 0.1 seconds are accepted, and all later ones are not."""
    load = kinesis.press(
        Saved(times=0), NAME, "x", ["a"], per_second=100, seconds=60, after_refusal=1, ticks=10
    )
    assert load.refused == [0.1, 0.5]
    assert load.refused_at_the_end(1) == 0.5
    assert len(load.accepted) == 90 + 50


def test_a_bad_record_does_not_stop_the_consumer(client):
    kinesis.send(client, NAME, [("k", b"not json"), ("k", b"[1]"), ("k", b'{"event_id": "1"}')])
    found = [record.event for record in kinesis.read_all(client, NAME)]
    assert found == [None, None, {"event_id": "1"}]


def test_the_first_of_two_equal_events_wins():
    twice = [{"event_id": "1", "n": 1}, {"event_id": "2", "n": 2}, {"event_id": "1", "n": 3}]
    assert kinesis.unique(twice) == twice[:2]
