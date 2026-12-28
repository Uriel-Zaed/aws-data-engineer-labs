# 06 · Redshift warehouse

A small data warehouse on Redshift Serverless with 5 million sales. The demo compares good and bad
table designs, and proves the difference with query plans and system tables instead of a stopwatch.

```mermaid
flowchart LR
    PY[demo.py] -->|SQL| API[Data API] --> RS
    subgraph S3[S3 bucket]
        RAW[raw/]
        EXP[export/ by month]
    end
    subgraph RS[Redshift Serverless, private, 4 RPU]
        T[Tables] --> MV[Materialized view]
    end
    RAW -->|COPY| T
    T -->|UNLOAD| EXP
    EXP -->|Spectrum| RS
    GLUE[Glue Data Catalog] -.->|table definitions| RS
```

```bash
make plan P=06   # preview
make demo P=06   # deploy, test, destroy
```

**This is the most expensive project.** Use `make demo`, which always destroys, rather than `make up`.

## What the demo proves

| Feature | Test |
|---|---|
| Cost limits | Size, query timeout and usage limit are checked before the first query |
| COPY | All rows arrive from Parquet, and a folder outside the role's policy is refused |
| A failed COPY | Loads nothing, and `SYS_LOAD_ERROR_DETAIL` names the line and column |
| Data API | Submitting returns at once, and a running query can be cancelled |
| Distribution: KEY | A join on the shared key moves no rows, in the plan and in the system tables |
| Distribution: ALL | A small table copied to every node joins without moving rows |
| Skew | Distributing by customer fills one slice more than the others |
| Sort key | With all rows on one slice, finding one day reads a small part of them. Without the key it reads all |
| Materialized view | Same result from far fewer rows. It is out of date until REFRESH |
| UNLOAD | Parquet files in one folder per month |
| Spectrum | Files in S3 join with a local table, and a month filter reads 1 of 6 partitions |
| DELETE and VACUUM | Deleted rows stay in storage until VACUUM |
| GRANT and REVOKE | An analyst reads two columns, not the price, and then nothing |
| Monitoring | `SYS_QUERY_HISTORY` has the failed queries too |

The SQL is in [sql/](sql). Only 1 MB is uploaded; [04_sales.sql](sql/04_sales.sql) multiplies it inside
Redshift. [The tests](../../tests/test_06_warehouse.py) run that SQL on DuckDB and compare the result with
numbers calculated in Python. Plans, slices, COPY, UNLOAD, Spectrum and VACUUM exist only in Redshift, so
only the demo can test them.

## Result

Run on 2026-12-28 in `us-east-1`: all 34 checks passed. Deploying, testing and destroying took 10 minutes in
total, and nothing was left running.

| Design choice | Good | Bad |
|---|---|---|
| Rows sent between slices for a join | 0 (shared key) | 71,700 (EVEN) |
| Fullest slice compared with the emptiest | 1.04x (`order_id`) | 154x (`customer_id`) |
| Rows read to find one day, all rows on one slice | 128,978 (sort key) | 5,015,700 (none) |
| Rows read for totals by month | 6 (materialized view) | 5,015,700 (table) |

The first full run failed on the sort key, because the 5 million rows were spread over so many slices that
no slice had a block to skip. That is why the test now puts all rows on one slice.

## Worth remembering

- **Choose KEY for large tables that are joined together, ALL for small ones, EVEN when nothing fits.**
  AUTO is the default. A good key has many values that occur equally often.
- **In a plan, `DS_DIST_NONE` and `DS_DIST_ALL_NONE` are good.** `DS_BCAST_INNER` and `DS_DIST_BOTH` mean
  that rows travel between slices.
- **A sort key works through block metadata.** Redshift stores the lowest and highest value of every 1 MB
  block and skips blocks that cannot match. It cannot skip part of a block, so a sort key does nothing for
  a table that is small for its number of slices: our 5 million sales, spread out, are read completely.
- **COPY from Parquet matches columns by position**, and the types must fit. MAXERROR is only for text
  formats.
- **VACUUM and materialized views affect each other.** VACUUM keeps deleted rows that an outdated view
  still needs, and a manual VACUUM can force the view's next refresh to start from scratch.
- **Serverless has the SYS views.** The STL, STV, SVL and SVCS views in many examples only hold data on
  provisioned clusters.
- **The Data API needs a workgroup name.** Without one, it uses the "express" configuration with 64 RPU,
  16 times the size used here. The helper in [redshift.py](../../src/labs_common/redshift.py) refuses that.
- **Older course material says 32 RPU is the minimum.** It is 4 now, in some regions.

## Not covered

| Topic | Reason |
|---|---|
| Workload management (WLM), short query acceleration | One user on the smallest size has no queue to manage |
| Resizing, concurrency scaling | Features of provisioned clusters; Serverless scales by RPU, which is capped here |
| Redshift ML | Training runs on SageMaker AI and is billed separately |
| Snapshot copy grants | Need a KMS key and a snapshot in a second region |
| Federated queries, data sharing, Lambda UDF | Part of project 07 |

## Cost

An estimated $0.25 or less per run. Compute costs $0.375 per RPU-hour, so 4 RPU cost $1.50 for each hour
in which queries run. It is billed by the second with a minimum of 60 seconds, and an idle workgroup costs
nothing for compute. Reading system tables counts as a query.

Four limits protect the budget: 4 RPU as the maximum size, 5 minutes per query, cancelling whatever the
demo stops waiting for, and a usage limit that refuses queries after 4 RPU-hours ($1.50) in a month. A
new deployment starts a new count.

Nothing should be left behind except `AWSServiceRoleForRedshift`, a free role that AWS creates in an account the
first time Redshift is used.
