# 16 · Kinesis and Firehose

Orders arrive as a stream, one event at a time. This project overloads one shard on purpose, splits it, and shows that
nothing gets lost or out of order. Meanwhile Firehose writes the same events to S3 as Parquet.

```mermaid
flowchart LR
    P[Producer] -->|partition key| S1 & S2
    subgraph Kinesis stream
        S1[Shard 1<br>overloaded, then split]
        S2[Shard 2]
    end
    S1 & S2 --> C[Our consumer]
    S1 & S2 --> F[Firehose]
    F -->|every 60 seconds| L[(S3<br>Parquet)]
    F -->|broken records| E[(S3<br>errors/)]
```

```bash
make plan P=16   # preview
make demo P=16   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Order | The events of one customer share a key, so they share a shard and stay in order |
| Duplicates | A producer that has to send again creates a copy, and the consumer drops it by its id |
| Hot shard | Two busy customers overload one shard, while the other one has nothing to do |
| Splitting | A split between the two solves it |
| Hot key | Splitting does not help a single busy customer, but several keys for this customer do |
| Resharding | Whoever reads the old shard first still gets everything in order |
| Broken records | The consumer and Firehose set them aside and go on |
| Firehose | Events arrive in S3 as Parquet, without any code of ours, and also without removing copies |

- [stream.py](stream.py) has the producer and the consumer
- [firehose.tf](terraform/firehose.tf) has the delivery to S3

## Result

Written, not run to the end yet.

## Too much for a shard

A shard accepts 1,000 records or 1 MB a second. Beyond that, `ProvisionedThroughputExceededException`.

It is not that strict for short peaks, though. On the first run of this demo, a shard took 1,600 records a second for
10 seconds and refused none. A shard can go above its limit for a while with capacity it has saved up. AWS describes
this only for [large records](https://docs.aws.amazon.com/streams/latest/dev/large-records.html), so do not count on
it. The demo goes on until the shard refuses.

| Cause | What helps |
|---|---|
| A short peak | Try again, with longer and longer pauses |
| Too few shards | Split shards, or use the on-demand mode |
| Many keys, unlucky spread | Split the hot shard |
| A single busy key | Add a number to the key. The events of this key then lose their common order |
| Many small records | Pack several into one (the KPL calls this aggregation) |

## Kinesis, Firehose or MSK?

| | Kinesis Data Streams | Firehose | MSK (Kafka) |
|---|---|---|---|
| Made for | Several consumers, each at its own pace | Delivering to S3, Redshift, OpenSearch and others | Teams that use Kafka already |
| Delay | Below a second | Seconds to minutes | Below a second |
| Read again | Yes, 24 hours up to 365 days | No | Yes, as long as you like |
| To manage | Shards, or nothing in on-demand mode | Nothing | Brokers, partitions, and access through a VPC |
| Smallest price | $0.015 per shard and hour | $0.029 per GB, nothing when idle | Serverless: $0.75 per hour |

## Worth remembering

- **`PutRecords` can fail for some records only**, and still returns successfully. Check `FailedRecordCount`.
- **`PutRecords` does not promise the order.** `PutRecord` with `SequenceNumberForOrdering` does.
- **Both sides can create copies:** a producer that tries again, and a consumer that restarts. Give each event an id.
- **Reading is limited too:** 2 MB and 5 calls a second per shard, shared by all consumers. With enhanced fan-out each
  consumer gets 2 MB for itself, for an extra price.
- **The iterator says where to start:** `TRIM_HORIZON` is the oldest record, `LATEST` only what comes from now on.
- **A growing `IteratorAgeMilliseconds`** means that a consumer cannot keep up.
- **After a split,** the demo does not trust the state `ACTIVE`. It sends test events until they reach the new shards.
- **Firehose starts at `LATEST`.** What was in the stream before is not delivered.
- **Firehose writes when its buffer is full or its time is up.** For Parquet the buffer is at least 64 MB.

## Cost

An estimated $0.10 per run. The stream is billed per shard and hour, also when it is idle, so do not leave it running.
