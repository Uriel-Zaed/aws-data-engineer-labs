# 02 · Secure S3 data lake

A small data lake with the S3 features that protect data, limit who sees it and react to new files.
The demo tests each feature against AWS instead of only configuring it.

```mermaid
flowchart LR
    PY[demo.py] -->|Parquet| RAW
    PY -->|Parquet by month| CUR
    subgraph LAKE[Lake bucket: versioned, KMS, TLS only]
        RAW[raw/]
        CUR[curated/]
    end
    RAW -->|new .parquet| SQS[[SQS queue]]
    CUR -->|replication| REP[(Replica bucket)]
    CUR --> AP{{Access point}} --> AN[Analyst role]
```

```bash
make plan P=02   # preview
make demo P=02   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Default encryption (SSE-KMS) | An upload that asks for no encryption is still encrypted with our key |
| Byte-range reads | Only the last 4 bytes of a file are fetched |
| Versioning | A deleted file is recovered by removing its delete marker |
| Access point | The analyst reads `curated/`, but not `raw/`, and cannot go to the bucket directly |
| TLS-only policy | The same request works over HTTPS and is refused over HTTP |
| Event notifications | A new file in `raw/` puts a message on the queue |
| Replication | Every `curated/` file reaches the replica unchanged, and `raw/` does not |
| Lifecycle | Configuration only: the first transition would take 30 days |

## Result

Run on 2026-12-23 in `us-east-1`: all 13 checks passed. Deploying, testing and destroying took
3.5 minutes in total, and nothing was left running.

## Worth remembering

- **Replication skips KMS-encrypted objects** unless `sse_kms_encrypted_objects` is on, and the role
  needs permission to use the key.
- **Replication is not retroactive.** It covers new objects only; older ones need S3 Batch Replication.
- **Deleting a versioned object** only adds a delete marker. The data stays, and is billed, until the
  old version is removed. That is why the lifecycle rules clean up old versions.
- **Bucket keys** let one KMS call cover many objects, which lowers the KMS bill.
- **New IAM roles are not visible everywhere at once.** The first run failed with "Invalid principal"
  because a policy named a role that was 4 seconds old. `access.tf` now waits before using it.
- **An explicit deny wins**, so the TLS rule applies to administrators too.

## Cost

An estimated $0.05 or less per run. The KMS key is the main item: $1 a month, charged by the hour.
After `destroy` the key waits 7 days before AWS deletes it, at no charge.
