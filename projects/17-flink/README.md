# 17 · Managed Service for Apache Flink

Project 16 moved orders from place to place. This one calculates with them while they arrive: orders and revenue per
minute and category, although some orders come late, twice, or broken.

```mermaid
flowchart LR
    P[Orders] --> I[Kinesis<br>orders]
    I --> F
    subgraph F [Flink application]
        W[Windows of 1 minute] --> C[Drop copies, count, add up]
        L[Too late, or without a time?]
    end
    C -->|count| O[Kinesis<br>results]
    L -->|late, no time| O
    F <-.->|state| S[(Snapshot)]
```

```bash
make plan P=17   # preview
make demo P=17   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Event time | Orders count for the minute they were placed in, in whatever order they arrive |
| Windows | A result appears once, when the minute is over |
| Watermark | An order that is up to 30 seconds late still counts |
| Too late | A later one is reported, instead of getting lost without a word |
| Duplicates | A copy does not count, even if Flink stopped in between |
| Broken records | They are skipped, and orders without a time are reported |
| Snapshots | After a stop, Flink goes on in the middle of a minute, and repeats no result |

- [app/main.py](app/main.py) is the whole application: two tables and two queries in SQL
- [package.py](package.py) puts it into a zip file with the Kinesis connector, which AWS does not include
- [test_17_flink.py](../../tests/test_17_flink.py) runs the whole demo with a Flink on your own computer

## Result

Run on 2026-12-31 in `us-east-1`: all 8 checks passed. Deploying, testing and destroying took 9 minutes in total, and
nothing was left running.

| Step | Took |
|---|---|
| First start | 135 seconds |
| Stop, with a snapshot | 62 seconds |
| Start from the snapshot | 73 seconds |

So a planned stop makes the results about two minutes late, but it loses nothing.

Two attempts ended before Flink started. One was a mistake in the demo. On the other, AWS refused to create the
application, because it still knew the tags of the one with the same name that was deleted minutes before. Now every
deployment has its own name.

## When is a minute over?

A stream has no end, so Flink cannot know whether another order of 10:00 will follow. It has to decide, and the
**watermark** is this decision: "I do not expect anything older than this any more." Here it is 30 seconds behind the
latest order.

| Order arrives | Watermark | What happens |
|---|---|---|
| 10:00:40 | 10:00:10 | Counts for 10:00 |
| 10:01:20 | 10:00:50 | Counts for 10:01. The minute 10:00 stays open |
| 10:00:55 | 10:00:50 | Late, but counts |
| 10:01:35 | 10:01:05 | The minute 10:00 is over, and its result is written |
| 10:00:58 | 10:01:05 | Too late, and reported |

A longer wait misses fewer orders, but every result comes later. Only orders move the watermark, not the clock. So the
last minute stays open until somebody orders again, and with several shards, one without orders holds back all others.
The setting `source.idle-timeout` prevents that.

## Windows

| Window | Cuts the stream into | Example |
|---|---|---|
| Tumbling | Pieces of the same length, without overlap | Revenue per minute (used here) |
| Sliding (hopping) | Pieces of the same length that overlap | The last hour, updated every minute |
| Session | Activity until a pause of a given length | One visit to the shop |

## Which one for a stream?

| | Good for |
|---|---|
| Firehose | Delivering to S3 or Redshift, without calculating |
| Lambda | Handling each event or small batch by itself |
| Flink | Everything that has to remember something: windows, joins of streams, patterns |
| Spark Streaming (Glue, EMR) | The same in small batches, for teams that already use Spark |

## Worth remembering

- **State** is what Flink remembers: open minutes, known ids. For a crash it is saved in a checkpoint every minute. For a
  planned stop it is saved in a snapshot.
- **"Exactly once" ends at the Kinesis stream.** After a crash, Flink may write some results a second time. The
  reader must not mind, so here a minute that comes twice counts once.
- **State needs an end.** The ids are only kept until their minute is over. Remembering them forever would need more
  and more memory.
- **The name changed.** The service was called Kinesis Data Analytics, and its API and IAM names still say so.

## Cost

Flink costs $0.11 an hour for each unit (KPU), by the second: one for the work and one that AWS always adds. The two
streams cost $0.03 an hour. An estimated $0.05 per run, but $180 a month if it is left running.
