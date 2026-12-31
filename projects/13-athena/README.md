# 13 · Athena and the Glue Catalog

600,000 clicks lie in S3 as CSV files. Athena answers questions about them with SQL and without a server, and every
step here makes the same question read less.

```mermaid
flowchart LR
    F[(S3 raw/<br>CSV per month)] --> C[Glue crawler]
    C -->|writes definitions| G[Glue Data Catalog]
    G -->|where and what| A[Athena]
    F --> A
    A -->|CTAS| P[(S3 curated/<br>Parquet)]
    A -->|MERGE| I[(S3 curated/<br>Iceberg totals)]
    E[Engineers] -->|workgroup| A
    N[Analysts] -->|workgroup with<br>a 10 MB limit| A
```

```bash
make plan P=13   # preview
make demo P=13   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Crawler | It writes a table with columns and partitions from nothing but the files |
| New partitions | The crawled table does not see a new month until it is added. Partition projection sees it at once |
| Partition pruning | A filter on the partition skips the files of other months |
| Parquet | The same question reads only the columns it needs |
| Result reuse | The same query again reads nothing |
| Iceberg | `MERGE` adds a month to a table of totals, and the old totals can still be read |
| Workgroups | A query of an analyst that would read more than 10 MB is stopped |
| Permissions | An analyst cannot switch to the workgroup without the limit |

- [sql/](sql) has the queries. [clicks_parquet.sql](sql/clicks_parquet.sql) turns CSV into Parquet with one statement
- [catalog.tf](terraform/catalog.tf) has both ways to define a table, and [workgroups.tf](terraform/workgroups.tf)
  the limits
- [athena.py](../../src/labs_common/athena.py) runs a query and calculates its price

[The tests](../../tests/test_13_athena.py) check the settings against the data. The queries themselves can only be
proven by AWS.

## Result

Run on 2026-12-31 in `us-east-1`: all 14 checks passed. Deploying, testing and destroying took 5 minutes in
total, and nothing was left running.

The top 10 products of January, asked in four ways. All gave the same answer:

| Way | Read | Time | Price of a million such queries |
|---|---|---|---|
| CSV, filter on the time | 23.38 MB | 1.2 seconds | $114 |
| CSV, filter on the partition | 3.95 MB | 0.7 seconds | $48 |
| Parquet, filter on the partition | 0.14 MB | 0.8 seconds | $48 |
| The same query again, result reused | 0 MB | 0.2 seconds | $0 |

Parquet read 28 times less than CSV and still costs the same here, because Athena bills at least 10 MB. The
difference pays off with larger data.

The crawler took `clicked_at` for a `string`, although it holds dates and times, and all numbers for `bigint`. The
definition written by hand has a `timestamp`. Check what a crawler guessed before relying on it.

## Two ways to define a table

| | Crawler | Written by hand, with partition projection |
|---|---|---|
| Columns | Guessed from the files | Exactly what we say |
| New partitions | After the next crawl, or `ALTER TABLE ADD PARTITION` | At once: Athena calculates them |
| Good for | Files we do not know yet | Folders with a fixed pattern, such as dates |
| Works in | Everything that uses the catalog | Athena only |
| Cost | $0.44 per DPU-hour | Free |

`MSCK REPAIR TABLE` also adds partitions, by listing all folders. That gets slow when there are many.

## Worth remembering

- **Athena costs $5 per TB it reads**, and at least 10 MB per query. Partitions, Parquet or ORC, and compression are
  the ways to pay less, and the ways to be faster.
- **A cancelled query is billed** for what it had read. A failed one is not, and neither are statements such as
  `CREATE TABLE`.
- **Many small files are slow.** Aim for 128 MB or more per file.
- **The catalog holds no data.** Dropping an external table leaves its files in S3.
- **CTAS writes at most 100 partitions** per statement. `INSERT INTO` adds more.
- **`UPDATE`, `DELETE` and `MERGE` need an Iceberg table.** On plain files, Athena can only add.
- **Workgroups** separate teams, their costs, limits and history.
- **Athena uses the rights of the person asking:** Athena, the catalog and S3 all have to allow it.
- **Federated queries** reach other sources, such as DynamoDB or RDS, through a Lambda function.
- **Athena is not for** many small, fast lookups or for heavy ETL. That is the work of a database, and of Glue.

## Cost

An estimated $0.15 to $0.20 per run, almost all of it for the crawler: it is billed for at least 10 minutes, even
when it needs one. The queries together cost less than a cent.

The log group `/aws-glue/crawlers` is shared by all crawlers of an account. This project creates it, so if yours
exists already, import it or remove it from [catalog.tf](terraform/catalog.tf).
