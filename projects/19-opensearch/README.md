# 19 · OpenSearch Service

A shop needs a search that forgives typos and knows that "sneakers" are shoes. This project builds one, looks at how an
index is split into shards, and lets old logs delete themselves.

```mermaid
flowchart LR
    U[Shop] -->|signed request| D
    X[Stranger] -->|no signature| N[403]
    subgraph D [OpenSearch domain, one node]
        P[products<br>1 shard]
        A([alias orders]) --> O2[orders-v2<br>2 shards]
        O1[orders-by-id<br>3 shards] -->|reindex| O2
        L[logs-2026-01] -->|policy| G[deleted]
    end
```

```bash
make plan P=19   # preview
make demo P=19   # deploy, test, destroy (creating and deleting the domain takes a while)
```

## What the demo proves

| Feature | Test |
|---|---|
| Access | Without a signature of the right IAM user, AWS answers 403 |
| Full text | "run shoes" finds "Running shoes for the road" first, and socks that mention running shoes later |
| Typos and synonyms | "headfones" finds headphones, and "sneakers" finds shoes |
| Filters and counts | One request finds products up to a price, and counts them per category |
| Bulk | One bad document does not stop the others, and the answer is still 200 |
| Refresh | A search only finds a new document after a refresh |
| Shards | Spread by order id, they are even. Spread by customer, a search asks 1 shard, but one shard gets too big |
| Aliases | An index with another number of shards takes over, and no query has to change |
| Replicas | A copy on a single node is impossible, so the state is yellow |
| Lifecycle | A policy deletes old logs, and nothing else |

- [search.py](search.py) signs and sends the requests
- [products.py](products.py) has the mapping and the queries

## Result

Run on 2026-12-31 in `us-east-1`: all 16 checks passed in 49 minutes, and nothing was left running. Most of that was
waiting for AWS:

| Step | Took |
|---|---|
| Creating the domain | 18 minutes |
| All searches and shards | about a minute |
| Until the policy had deleted the logs | 16 minutes, although they only had to be one minute old |
| Deleting the domain | 14 minutes |

A policy is only checked every 5 minutes or more, and each check does one step: attach, decide, delete. For a limit of
30 days that does not matter.

10,000 orders in 3 shards: spread by order id, the biggest shard had 34% of them. Spread by customer, it had 49%.

The first run stopped halfway. AWS refused a request because its address had a comma in it, which has to be encoded
before signing. A local OpenSearch does not check signatures, so the local tests could not find this.

## How a search finds "running" with "run"

A field of the type `text` goes through an **analyzer**. It makes everything lower case, drops words like "for" and "the",
and cuts every word down to its stem: `Running shoes for the road` becomes `run`, `shoe`, `road`. The query goes the same
way, so "run shoes" fits. A field of the type `keyword` stays as it is: right for filters, counts and sorting.

## Shards

An index is split into **primary shards**. Each document belongs to one of them, which the hash of its id decides.
**Replicas** are copies of them on other nodes. They help if a node fails, and they answer searches too.

| Question | Rule of thumb |
|---|---|
| How big? | 10 to 30 GB for a search, 30 to 50 GB for logs |
| How many? | Size of the index divided by the size of a shard. Too many small shards cost memory |
| Can I change it later? | Replicas: at any time. Primaries: only with a new index, so use an alias from the beginning |

## Which kind of storage for logs?

| | Where | Good for |
|---|---|---|
| Hot | Disks of the data nodes | Today's logs: writing and frequent searches |
| UltraWarm | S3 with a cache, read-only | Weeks: searches now and then |
| Cold | S3, detached | Months: attach it again before a search |

A lifecycle policy (ISM) moves an index from one to the next, and deletes it in the end. Small T3 nodes like this one
cannot use UltraWarm.

## Worth remembering

- **OpenSearch is not a database for orders.** It has no transactions, and a search lags behind. Keep the original in
  another place, such as DynamoDB, and feed OpenSearch from there.
- **The state of the cluster:** green is good. Yellow means that a copy is missing. Red means that data is missing.
- **Three dedicated master nodes** keep a production cluster stable: with an even number, no side may have a majority.
- **Snapshots** go to S3. AWS makes one every hour by itself and keeps it for 14 days.
- **Serverless** needs no nodes, but its cost is counted in OCUs ($0.24 an hour each), and some features are missing.

## Cost

The node costs $0.036 an hour, started hours count in full, and 10 GB of disk cost $1.22 a month. An estimated $0.05 per
run, but $27 a month if it is left running.
