# 11 · Database migration

A shop's database moves from Aurora to S3 with AWS DMS, while its customers keep ordering. First DMS copies
everything (full load), then it sends every change (change data capture, CDC). SQL turns both into the current
tables again.

```mermaid
flowchart LR
    C[Customers] -->|insert, update, delete| A[(Aurora<br>PostgreSQL)]
    subgraph VPC without internet access
        A -->|full copy, then<br>log of changes| D[DMS replication<br>instance]
    end
    D -->|S3 endpoint| S[(S3<br>Parquet files)]
    S --> R[latest.sql<br>newest state of each row]
    A -.->|compared row by row| R
```

```bash
make plan P=11   # preview
make demo P=11   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Private network | DMS reaches Aurora, S3 and Secrets Manager without internet access |
| Full load and CDC | Orders keep changing during the copy, and the result still equals Aurora in every value |
| Order of changes | Rows that are deleted and inserted again, or changed several times at once, end up right |
| Transactions | Nothing of a cancelled transaction arrives |
| Table mappings | A table that is excluded and the email addresses never leave the database |
| Interruption | DMS is stopped, orders go on, and after resuming nothing is missing |

- [latest.sql](latest.sql) is the main idea of the project: from many changes to one current table
- [table-mappings.json](terraform/table-mappings.json) says what DMS copies, and what it leaves out or adds
- [shop.py](shop.py) plays the customers, and [migration.py](migration.py) controls DMS

[The tests](../../tests/test_11_database_migration.py) check the rebuilding locally with files like those of DMS.
Whether DMS really writes such files can only be proven by AWS.

## Result

Run on 2026-12-28 in `us-east-1`: all 9 checks passed, in 34 minutes from deploying to the last resource destroyed.
After the last check the script itself ended with an error, because it stopped a task that DMS called "not
running". That step was not needed and is gone. The corrected script has only been rehearsed locally.

| Measured | Result |
|---|---|
| Full copy of 2,000 orders and 200 customers, from starting the task | 28 seconds |
| Rounds of changes made during that time | 7 |
| Orders in Aurora and rebuilt from S3, before the interruption | 2,017 and 2,017 |
| Orders in Aurora and rebuilt from S3, after the interruption | 2,024 and 2,024 |
| Creating the DMS replication instance | 12 minutes 41 seconds |
| Deleting the Aurora instance | 11 minutes 11 seconds |

DMS 3.6.1 signs in with passwords stored as `scram-sha-256`, the default of Aurora PostgreSQL 17. The DMS guide
does not say so, which is why the demo would fall back to `md5`.

## From changes to a table

DMS does not change files in S3. It adds rows, and each says what happened:

| Op | order_id | status | change_seq |
|---|---|---|---|
| I | 7 | pending | (empty: from the full copy) |
| U | 7 | shipped | 2026...01 |
| D | 7 | | 2026...02 |

For every key only the newest row counts, and if it is a delete, the key is gone. The same SQL works in Athena,
and `MERGE` does it in Iceberg, Delta Lake and Redshift.

The time of the commit is not enough to sort by, because all changes of a transaction share it. `change_seq`
comes from `$AR_H_CHANGE_SEQ`, a number that DMS counts up with every change.

## Worth remembering

- **Three kinds of tasks:** full load, full load and CDC, or CDC only.
- **The source stays in use.** That is the reason to choose DMS over a dump and a restore.
- **The parts:** a replication instance (or DMS Serverless), two endpoints, and a task. At least one endpoint has
  to be in AWS.
- **DMS moves data, not the design.** Converting tables and code from another engine, such as Oracle to Aurora, is
  the job of the Schema Conversion Tool or DMS Schema Conversion. The same engine on both sides needs neither.
- **Multi-AZ** gives the replication instance a standby in another zone.
- **PostgreSQL needs logical replication.** `rds.logical_replication = 1` is a static parameter, so an existing
  database has to restart.
- **A stopped task is dangerous for the source.** Its replication slot keeps the log until DMS comes back, and
  the disk can fill up. Delete tasks that are no longer needed.
- **Tables need a primary key** for updates and deletes. A delete row holds nothing but that key.
- **Two roles have fixed names:** `dms-vpc-role` and `dms-cloudwatch-logs-role`. The console creates them, and
  Terraform and the API do not. This project creates them, so if your account has them already, import them or
  remove them from [access.tf](terraform/access.tf).

## Cost

About $0.20 per run, estimated: Aurora at up to $0.12 an hour, DMS at $0.04, the endpoint for
Secrets Manager at $0.01, and storage. The endpoint for S3 is free. The two secrets and the logs are a few cents
at most.

Deploying and destroying take most of the time, because databases and replication instances start slowly.
