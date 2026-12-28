# 09 · Lambda file pipeline

A CSV file arrives in S3, and a Lambda function turns it into Parquet. Most of the work is in what can go
wrong: bad rows, broken files, and events that arrive twice.

```mermaid
flowchart LR
    U[Shop] -->|CSV| I[(incoming/)]
    I -->|event| L[Lambda<br>pipeline.py]
    L -->|good rows| C[(curated/<br>Parquet)]
    L -->|bad rows and reasons| R[(rejected/)]
    L <-->|finished before?| D[(DynamoDB)]
    L -.->|failed 3 times| Q[SQS queue]
```

```bash
make plan P=09   # preview
make demo P=09   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| S3 event | An uploaded file starts the function, also with a space and a plus in its name |
| Bad rows | 7 of 10 rows are set aside with a reason, and the other 3 go on |
| Repeated event | The same event a second time is skipped |
| Many files at once | 24 files arrive together, and all 2,000 orders are there exactly once |
| Memory | The same calculation is faster with 1,769 MB than with 512 MB |
| Timeout | A function that needs longer than its timeout is stopped |
| Retries | A broken file is tried 3 times, and then its event waits in a queue with the error |
| Correction | The corrected file under the same name is processed |

- [clean_orders.py](functions/clean_orders.py) checks the rows and knows nothing about AWS
- [pipeline.py](functions/pipeline.py) is the Lambda function around it
- [bench.py](functions/bench.py) is the calculation for the memory and timeout tests

[The tests](../../tests/test_09_file_pipeline.py) run the function locally with `moto`, which imitates S3 and
DynamoDB. Events, retries, memory and timeouts can only be proven by AWS.

## Result

Run on 2026-12-28 in `us-east-1`: all 12 checks passed. Deploying, testing and destroying took 6 minutes in
total, half of it waiting for the retries, and nothing was left running.

| The same calculation | Time | Compute for a million runs |
|---|---|---|
| 512 MB | 4.94 s | $33 |
| 1,769 MB | 1.44 s | $33 |

With 3.5 times the memory it was 3.4 times as fast, **for the same price**. That holds for work that keeps
the processor busy. A function that mostly waits for something else would only become more expensive.

For the 24 files that arrived together, Lambda had started 4 environments and reused them.

## Running twice must be safe

S3 delivers an event at least once, so sometimes twice, and Lambda repeats a run that failed. The function
is **idempotent**: a second run does no harm.

- The name of the output depends only on the name of the input, so a repeat overwrites and never adds.
- A DynamoDB table remembers the fingerprint (ETag) of the content that was finished last for each file.
- That note is written last, so a run that dies halfway is not mistaken for a finished one.

One gap is left open: if two versions of a file arrive within the same few seconds, two runs overlap and the
older one can finish last. Processing the events of a file one at a time, for example through a FIFO queue,
would close it.

## SAM and Terraform

[sam/template.yaml](sam/template.yaml) describes the same pipeline for AWS SAM, for comparison only. It is not
deployed here, and a test checks that both use the same settings.

| | SAM | Terraform |
|---|---|---|
| Made for | Serverless applications on AWS | Anything, in any cloud |
| Works through | CloudFormation, which keeps the state in AWS | The AWS API, with its own state file |
| Trigger, permission and role | A few lines, written by SAM | Each one written out |
| Permissions | Ready-made policies, for a whole bucket | Any detail, here per folder |
| Extras | Runs functions locally, `sam sync` for fast updates | Plans across all kinds of resources |

## Worth remembering

- **Never write to the place that triggers the function**, or it calls itself without end. Use another
  bucket or, as here, a prefix.
- **S3 calls Lambda asynchronously.** Lambda then tries 3 times in total and can send what still fails to a
  destination or a dead-letter queue. With a synchronous call, the caller has to repeat it.
- **Kinesis is different:** a failing batch is repeated until it works or the data expires, which holds up its
  shard.
- **Limits:** 15 minutes, 10,240 MB of memory and of `/tmp`, and 250 MB of code with all layers unpacked.
- **Processor time comes with memory.** 1,769 MB is one whole processor, so more memory can cost about the same.
- **Concurrency:** the course says 1,000 runs at once per Region. New accounts can start much lower; ours had 10.
  Asynchronous events that do not fit wait and are tried again.
- **File names are encoded in S3 events.** A space arrives as `+`.
- **Permission goes both ways:** the role says what the function may do, and a resource policy says who may
  call it.

Not covered: Kinesis triggers, which come with the streaming projects, and mounting EFS, which needs a VPC.

## Cost

An estimated $0.01 or less per run. Everything here is billed per use, and an idle deployment costs next to
nothing.
