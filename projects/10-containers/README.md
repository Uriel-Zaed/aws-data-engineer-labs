# 10 · Containers

The cleaning job of [project 09](../09-lambda-file-pipeline), packed as a container image. The same image runs
once on ECS Fargate and many times on AWS Batch.

```mermaid
flowchart LR
    S[Code and Dockerfile] --> B[CodeBuild]
    B -->|push| R[(ECR<br>image)]
    R -->|pull| E[ECS task<br>on Fargate]
    R -->|pull| J[Batch jobs<br>on Fargate Spot]
    Q[Job queue] --> J
    I[(S3<br>incoming/)] --> E & J
    E & J --> C[(S3<br>curated/ and<br>rejected/)]
```

```bash
make plan P=10   # preview
make demo P=10   # deploy, test, destroy
```

Docker is not needed on your computer: CodeBuild makes the image in AWS.

## What the demo proves

| Feature | Test |
|---|---|
| Image | CodeBuild makes it and pushes it to ECR, under a tag that belongs to its content |
| ECS on Fargate | A container cleans a file and stops by itself, and does not run as root |
| Task role | Without it the container starts, but the code may not use S3 |
| Execution role | Without its rights the container never starts |
| Array job | One Batch job becomes 6, and each takes the file with its own number |
| Failing for good | A broken file is not tried again, because its exit code says so |
| Failing once | A job that fails on the first attempt is started again and succeeds |

- [job.py](container/job.py) is the program in the container. The cleaning is
  [clean_orders.py](../09-lambda-file-pipeline/functions/clean_orders.py) of project 09, not a copy of it
- [Dockerfile](container/Dockerfile) and [buildspec.yml](container/buildspec.yml) say how the image is made
- [demo_steps.py](demo_steps.py) talks to CodeBuild, ECS and Batch

[The tests](../../tests/test_10_containers.py) run the program locally with `moto`, which imitates S3. The image
itself, the roles and the retries can only be proven by AWS.

## Result

Run on 2026-12-28 in `us-east-1`: all 13 checks passed. Deploying, building, testing and destroying took 7
minutes in total, and nothing was left running.

| Step | Time |
|---|---|
| CodeBuild makes and pushes the image (132 MB) | 44 seconds |
| Fargate starts a container | 27 seconds |
| The container cleans one small file and stops | 19 seconds |

For one small file, starting took longer than the work. That is why Lambda suits short jobs, and containers
suit long ones or many files per run.

## The two roles

| | Execution role | Task role |
|---|---|---|
| Used by | AWS, to start the container | Our code inside it |
| Needed for | Downloading the image, writing logs, reading secrets | S3, DynamoDB and so on |
| When it is missing | The container never starts | It starts, and the code is refused |

Batch calls the second one the job role. On EC2 instances there is a third, the instance profile, which the ECS
agent uses.

## Where to run code

| | Good for | Limits and cost |
|---|---|---|
| Lambda | Short work, started by events | 15 minutes, 10 GB of memory. Nothing to pay while idle |
| ECS on Fargate | Longer work and services, without servers | Billed per second, at least 1 minute |
| ECS on EC2 | Steady load, GPUs, special instances | You look after the instances |
| AWS Batch | Many jobs from a queue, with retries and arrays | Free itself. You pay for Fargate or EC2 below it |
| EKS | Teams that already use Kubernetes | $0.10 an hour for each cluster, plus the compute |
| Glue | ETL with Spark, without a container | Comes with the Data Catalog |

EKS is left out of the demo: the cluster alone would cost more than everything else here, and it would run the
same image.

## Worth remembering

- **An image is built once and runs the same everywhere.** ECR stores it, and ECS, Batch and EKS run it.
- **A task definition is the recipe, and a task is one run of it.** A service keeps tasks running. A task on its
  own, as here, is for work that ends.
- **Exit codes are the interface.** Batch sees nothing else of the program, and can decide by them.
- **Fargate Spot is much cheaper and can be taken back** with a warning of 2 minutes. Use it for work that may be
  repeated, and give it retries.
- **Jobs that may run twice must be safe to run twice.** Here a second run overwrites the same files.
- **Array jobs** have up to 10,000 children. `AWS_BATCH_JOB_ARRAY_INDEX` tells each one which part is its own.
- **Never use only `latest`.** Tags here are immutable and made from the content, so it is always clear which
  code ran.
- **Containers can mount EFS**, on Fargate too, when several of them need the same files.

## Cost

An estimated $0.05 or less per run. A container of this size costs about $0.01 for a full hour, and the build a
few cents at most. Nothing here has an hourly price while no container is running.

Nothing should be left behind except `AWSServiceRoleForBatch` and `AWSServiceRoleForECS`, two free roles that
AWS creates in an account the first time these services are used.

Batch also registers its own ECS task definition, `de-labs-clean-orders`, and leaves it there. It is only a
record and costs nothing. To retire it:

```bash
aws ecs deregister-task-definition --task-definition de-labs-clean-orders:1
```

The number at the end rises with every run.
