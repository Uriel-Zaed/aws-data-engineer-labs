# 03 · S3 Tables and Iceberg

Files in a data lake cannot be updated in place, and nothing stops two jobs from overwriting each
other. **Apache Iceberg** adds a table layer on top of the files that solves this. **Amazon S3 Tables**
is S3 storage made for Iceberg, where AWS also does the maintenance.

```mermaid
flowchart LR
    PY[demo.py<br/>PyIceberg] -->|Iceberg REST endpoint| TB
    subgraph TB[Table bucket]
        META[Metadata: snapshots,<br/>schema, partitions] --> FILES[Parquet files]
    end
    AN[Analyst role] -->|read only| TB
    AWS[AWS maintenance] -.->|compaction, clean-up| TB
```

```bash
make plan P=03   # preview
make demo P=03   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Hidden partitioning | A filter on `ordered_at` skips the files of other months |
| Row-level delete | One customer's rows disappear and no others |
| Upsert | One commit updates an order and inserts another |
| Time travel | The first snapshot still returns the original data exactly |
| Schema evolution | A renamed and an added column, without rewriting any file |
| Partition evolution | New files use a new layout and old files stay as they are |
| ACID | Of two conflicting writers, the second is refused |
| Expiring snapshots | Deleted rows stay visible in history until their snapshots expire |
| Access control | The analyst role can read the table but not write to it |
| Managed maintenance | Settings only: AWS runs these jobs hours later |

The Iceberg steps are in [orders_table.py](orders_table.py) and work with any catalog, so
[the tests](../../tests/test_03_orders_table.py) run them on a local one without AWS.

## Result

Run on 2026-12-23 in `us-east-1`: all 16 checks passed. Deploying, testing and destroying took
2.3 minutes in total, and nothing was left running.

## Worth remembering

- **Iceberg is mostly metadata.** Renaming a column or changing the partitions edits the metadata, not
  the data files.
- **Deleting is not forgetting.** Old snapshots still contain the rows. For a privacy request, expire
  the snapshots too. Even then the files stay until AWS removes them, which this project sets to
  3 days until a file is marked and 10 more until it is deleted.
- **S3 Tables has its own IAM actions**, such as `s3tables:GetTableData`. Ordinary `s3:` permissions do
  not apply.
- **S3 Tables refuses direct file deletes.** A refused writer leaves unused files behind, and AWS
  removes them later.
- **S3 Tables or Iceberg in a normal bucket?** S3 Tables costs a little more per GB and maintains the
  tables for you. In a normal bucket you schedule compaction and clean-up yourself.

## Cost

An estimated $0.01 or less per run.
