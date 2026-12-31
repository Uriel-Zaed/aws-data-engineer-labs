# 18 · Spark on EMR Serverless

One wholesale customer places 25% of all orders. When Spark joins orders with customers, all of these orders go to the
same worker, and everybody waits for it. This project measures that, and then solves it in three ways.

```mermaid
flowchart LR
    S[(S3<br>orders, customers)] --> J
    subgraph E [EMR Serverless application]
        J[Spark driver] --> W1[Worker 1<br>25% of the orders<br>+ its share]
        J --> W2[Worker 2]
        J --> W3[Worker 3]
    end
    E --> R[(S3<br>report, logs)]
```

```bash
make plan P=18   # preview
make demo P=18   # deploy, test, destroy
```

## What the demo proves

| Way | What happens |
|---|---|
| Plain join | All orders of a customer go to the same partition: one is busy, the others wait |
| Salting | The busy customer gets 24 keys instead of one, so its orders are spread |
| Adaptive execution | Spark notices the big partition by itself and splits it |
| Broadcast join | Every worker gets a copy of all customers, and the orders do not move at all |

All four have to find the same revenue as pandas. The demo also checks that the application starts and stops by itself,
and calculates the cost from what AWS bills for the job.

- [job/skew.py](job/skew.py) is the Spark job, with all four ways
- [stop.sh](stop.sh) stops the application before a destroy, because Terraform does not do that

## Result

Written, not run yet.

## What to do about skew

| Situation | What helps |
|---|---|
| One side of the join is small | Broadcast it. By default, Spark does so by itself below 10 MB |
| Both sides are big | Adaptive execution, on by default. It splits partitions that are over 256 MB **and** 5 times the median |
| That is not enough, or not a join | Salting |
| Counting or adding up | Usually nothing: Spark adds up on each worker first, and only sends the sums |

**Salting** has a price: the other table needs a copy of the customer for every salt. So the job only salts customers
that are too big for one partition. The salt comes from the order id and not from a random number, because a repeated
task would otherwise give the same order another salt.

## Where can Spark run on AWS?

| | You manage | Good for |
|---|---|---|
| Glue | Nothing | ETL with bookmarks and the catalog (project 14) |
| EMR Serverless | The size of the workers | Spark or Hive jobs without a cluster |
| EMR on EC2 | A cluster: primary, core and task nodes | Long-running work, HDFS, other tools, spot instances |
| EMR on EKS | A Kubernetes cluster | Teams that already have one |

On EC2, task nodes hold no data. So they are the ones to run as spot instances.

## Worth remembering

- **The slowest task decides.** More workers do not help against skew: the busy one stays just as busy.
- **An application is only a frame.** It costs nothing until a job brings workers, or until it keeps some warm
  (pre-initialized capacity).
- **Maximum capacity** limits what all jobs together can use. Here it is 14 vCPU.
- **Two kinds of rights:** the role belongs to the job. The user who starts it needs `iam:PassRole` for that role.

## Cost

Spark pays per second for vCPU ($0.042 an hour on ARM) and memory ($0.0046 per GB and hour), at least one minute for
each worker. An estimated $0.10 per run.
