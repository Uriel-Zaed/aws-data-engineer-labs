# 14 · Glue ETL

A shop sends its orders as JSON files. Two Spark jobs on AWS Glue check every row, judge the delivery as a whole,
and publish it as a Parquet table, but only if it can be trusted.

```mermaid
flowchart LR
    R[(raw/<br>JSON)] -->|only new files| C[Job 1: clean]
    C --> D[(draft/)]
    D --> P[Job 2: publish<br>data quality rules]
    P -->|passed| T[(curated/<br>Parquet table)]
    P -->|wrong rows| X[(rejected/)]
    P -.->|failed: nothing<br>is published| S[Stop]
    subgraph Glue workflow
        C
        P
    end
```

```bash
make plan P=14   # preview
make demo P=14   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Mixed types | Amounts that arrive as numbers and as text end up in one clean column |
| Workflow | The second job starts only after the first one succeeded |
| Catalog | The job creates the table and its partitions itself, without a crawler |
| Rejected rows | Wrong rows are set aside with a reason, and the rest goes on |
| Bookmark | A second run finds nothing new, and a corrected file is read again |
| Data quality | A delivery in dollars instead of cents is stopped, although every row looks fine |

- [orders.py](jobs/orders.py) checks the rows. It is plain Spark, so it also runs on a laptop
- [clean.py](jobs/clean.py) and [publish.py](jobs/publish.py) are the two jobs, with everything special to Glue
- [jobs.tf](terraform/jobs.tf) has the jobs, the workflow and its triggers

[The tests](../../tests/test_14_glue_etl.py) run the checks with a local Spark, and are skipped where it is missing,
as on GitHub. Install Java 17 and `pip install -e ".[spark]"` to run them. Bookmarks, rules and the workflow can
only be proven by AWS.

## Result

Run on 2026-12-31 in `us-east-1`: all 11 checks passed. Deploying, testing and destroying took 18 minutes in
total, and nothing was left running.

| The workflow runs with | Job 1 | Job 2 | Reaches the table |
|---|---|---|---|
| A messy delivery of 1,006 rows | 68 s | 63 s | 1,000 orders, and 6 rows are set aside |
| Nothing new | 47 s | 45 s | Nothing |
| 1,000 orders in dollars | 70 s | 61 s, failed on purpose | Nothing |
| The same file, corrected | 66 s | 58 s | 1,000 orders |

It took four attempts. The first three stopped early, because of the deployment and the demo script, not the Spark
jobs. Two of the reasons are worth knowing, and are listed below: the on-demand trigger, and `COMPLETED`.

## Why a draft?

The first job writes to `draft/`, the second one looks at it, and only then does anything reach the table. This is
called write, audit, publish. Readers of the table never see a bad delivery, not even for a minute.

Rows and deliveries need different checks. `order_id is missing` is a problem of one row. An average that drops by
a factor of 100 is a problem nobody can see in a single row.

## Worth remembering

- **A DynamicFrame** needs no schema and keeps mixed types as a `choice`. `resolveChoice` settles them: `cast`,
  `make_cols`, `make_struct` or `project`. A Spark DataFrame wants one type per column.
- **Bookmarks** need three things: the job option, a `transformation_ctx` for each source, and `job.commit()`.
  For S3 they compare the time a file was last changed.
- **A bookmark tracks what was read, not what was written.** Resetting it reads everything again, and does not
  remove earlier results.
- **Data quality rules** are written in DQDL and run inside a job or on a table of the catalog.
- **Triggers** start on demand, on a schedule, on the result of other jobs, or on an EventBridge event.
- **Terraform starts an on-demand trigger** right after creating it, unless it says `enabled = false`. The first run
  of this demo failed on that: the workflow was running already.
- **`COMPLETED` does not mean free.** Right after a workflow run ends, starting the next one can still fail with
  `ConcurrentRunsExceededException`. Try again after a moment.
- **Workflows are for Glue only.** To combine other services, use Step Functions or Airflow (MWAA).
- **Flex** jobs cost a third less and may wait for spare machines. Good for nightly work, not for urgent jobs.
- **Too slow or out of memory?** Look at the job metrics, then add workers or take larger ones. Group many small
  files with `groupFiles`.

## Cost

About $0.09 per run, for 0.28 DPU-hours. A job is billed per second and for at least 1 minute, here for 2 DPUs at $0.308
an hour. Starting up is slower than the work itself with data this small.

The log groups `/aws-glue/jobs/output` and `/aws-glue/jobs/error` are shared by all jobs of an account. This project
creates them, so if yours exist already, import them or remove them from [main.tf](terraform/main.tf).
