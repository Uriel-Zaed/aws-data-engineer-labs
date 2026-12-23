# 05 · Aurora PostgreSQL

The shop on a serverless Aurora cluster that nobody can reach over the network: every query goes through
the RDS Data API. The demo shows what a relational database adds, namely indexes, transactions and
locks, and searches products by similarity with pgvector.

```mermaid
flowchart LR
    PY[demo.py] -->|HTTPS + IAM| API[RDS Data API]
    API --> DB
    API -->|password| SM[Secrets Manager]
    subgraph VPC[VPC: two private subnets, no internet, no inbound rules]
        DB[(Aurora Serverless v2<br>0 to 1 ACU)]
    end
```

```bash
make plan P=05   # preview
make demo P=05   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Private by default | Configuration only: no public address, no inbound rules, encrypted, password kept by RDS |
| Scale to zero | Configuration only: the pause after 5 idle minutes is not waited for |
| Index | The plan of the same query changes from a full table scan to an index scan, with the same result |
| Atomicity | A sale that fails in its last step leaves no order, no item and the same stock |
| Isolation | An uncommitted order is visible in its own transaction only |
| Constraints | A sale above the stock, an unknown customer and a duplicate order are refused |
| Shared and exclusive locks | Two transactions share a lock, and `FOR UPDATE` is refused meanwhile |
| Waiting for a lock | `NOWAIT` and `lock_timeout` give up. Without them, PostgreSQL reports the second update as blocked, and it continues after the commit |
| Reading a locked row | A plain `SELECT` is not blocked and returns the last committed value |
| pgvector | Similar products under $150 match a calculation in Python |
| HNSW index | It finds at least 4 of the 5 exact results |
| Filters and HNSW | A filter can leave fewer rows than asked for, and iterative scans fix that |

The vectors are made up from each product's category plus some noise
([product_vectors.py](product_vectors.py)); there is no embedding model. The Data API helper is in
[aurora.py](../../src/labs_common/aurora.py). [The tests](../../tests/test_05_aurora_shop.py) cover
everything that needs no database, but not the SQL itself.

With only 200 products, PostgreSQL may rightly prefer to scan the table. For the vector searches the demo
therefore switches scans or indexes off, so that it can compare both ways.

## Result

Run on 2026-12-23 in `us-east-1`: all 28 checks passed, and nothing was left running. Deploying, testing
and destroying took 22 minutes, most of it waiting for AWS to create and delete the database instance.

| Asking for 5 kitchen products near a sports product | Rows returned |
|---|---|
| HNSW index, filter applied afterwards | 0 |
| The same with iterative scans | 5 |

An earlier run stopped during the deployment, because another `terraform init` replaced the shared provider
file while it was in use. Every deployment now runs [its own copy](../../scripts/lab.sh).

## Worth remembering

- **A foreign key does not create an index** in PostgreSQL. `orders.customer_id` needs its own.
- **Check the plan, not the time.** `EXPLAIN` shows which index is used. Run `ANALYZE` after a large
  load, because the planner decides by statistics, and it may rightly scan a small table.
- **`FOR UPDATE` blocks writers and other lockers, not plain reads.** PostgreSQL shows readers the last
  committed version of the row.
- **Two transactions that wait for each other are a deadlock.** Lock rows in the same order everywhere,
  and keep transactions short.
- **An HNSW index is approximate and filters afterwards.** `hnsw.ef_search` sets how many candidates it
  collects, and `hnsw.iterative_scan` lets it continue when a filter removes too many.
- **HNSW or IVFFlat:** HNSW gives better results for the same speed and works on an empty table. IVFFlat
  builds faster and smaller, but should be created after the data is loaded.
- **Data API limits:** one statement per call, 45 seconds per statement, 1 MiB per result, and a
  transaction ends after 3 minutes without a call. It suits Lambda functions and scripts, not large
  exports.
- **Do not repeat a write after a lost reply.** It may have run. The helper only retries when Aurora
  says that the cluster was paused, because then nothing ran.
- **A paused cluster** takes about 15 seconds to resume. Compute is free meanwhile, storage is not.
  An open connection, RDS Proxy or logical replication prevents the pause.

Not covered, with the reason:

- **Read replicas and failover.** A replica doubles the compute cost. Aurora already keeps six copies of
  the data in three availability zones, whatever the number of instances. A replica shares that storage,
  serves reads through the reader endpoint, and is promoted when the writer fails. With a single
  instance, Aurora has to create a new one, which takes longer.
- **Backtrack.** It rewinds a cluster in place, but only Aurora MySQL has it. With PostgreSQL, restore a
  backup to a new cluster (point-in-time recovery) or make a clone.

## Cost

An estimated $0.13 for a full hour, and less for a normal run. Prices are for `us-east-1`.

| Item | Price | One hour |
|---|---|---|
| Compute, at most 1 ACU | $0.12 per ACU-hour | $0.12 |
| Storage requests, fewer than 50,000 assumed | $0.20 per million | $0.01 |
| Storage, less than 1 GB | $0.10 per GB-month | under $0.001 |
| Secret | $0.40 a month | under $0.001 |
| Data API, a few hundred calls | $0.35 per million | under $0.001 |

The VPC, its subnets and the backup of one day are free. Destroying the cluster also deletes its secret
and automated backups, and no final snapshot is made.
