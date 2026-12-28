# 07 · Redshift integrations

Three ways for Redshift to use something outside its own storage: live rows in Aurora PostgreSQL, tables
of another warehouse, and code in Lambda. In none of them is data loaded first.

```mermaid
flowchart LR
    PY[demo.py] -->|SQL| API[Data APIs]
    API --> P & C & DB
    subgraph VPC[VPC: private, no internet]
        P[Producer<br>4 RPU] -->|federated query<br>port 5432| DB[(Aurora<br>0 to 1 ACU)]
        P -->|password| EP[Endpoint for<br>Secrets Manager]
        C[Consumer<br>4 RPU]
    end
    P -.->|datashare| C
    C -->|batches of rows| L[Lambda<br>mask_email]
```

```bash
make plan P=07   # preview
make demo P=07   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Cost limits | Size, query timeout and usage limit of both warehouses, checked before the first query |
| Network | Aurora accepts port 5432 from one security group only, and there is no way to the internet |
| Least privilege | The user for Redshift reads the products in Aurora and may not change them |
| Federated query | Sales in Redshift join with products in Aurora, with the right totals |
| Pushdown | `SYS_EXTERNAL_QUERY_DETAIL` has the query sent to Aurora: with the filter, and only matching rows returned |
| Live data | A changed price and a new product show up in the next query. A copy stays old |
| Read-only | An INSERT into Aurora through Redshift is refused |
| Data sharing | The consumer reads the shared rows without a table of its own, and sees a new row at once |
| Sharing is read-only | An INSERT that works on the producer is refused on the consumer |
| REVOKE | The consumer loses access, the producer keeps its data |
| Lambda UDF | 200 addresses are masked, each in the right row, and NULL stays NULL |
| Batches | `SYS_LUDF_DETAIL` counts far fewer calls than rows, and more calls with a limit of 10 rows |
| Errors in Lambda | A reported error fails the query with its message. A crash fails it too, with the reason in the log |

[The tests](../../tests/test_07_integrations.py) cover the Lambda function completely, and run the loading
and joining SQL on DuckDB. The network, sign-in, pushdown, sharing and batching exist only in AWS, so only
the demo can test them.

## Result

Run on 2026-12-28 in `us-east-1`: all 28 checks passed. Deploying, testing and destroying took 22 minutes in
total, and nothing was left running.

| Question | Answer |
|---|---|
| Products that crossed the network for a filter on one category | 7 of 40, because Aurora ran the filter |
| Shared rows the consumer read, without a table of its own | 4,940 |
| Lambda calls for 200 rows | 2, or 20 with at most 10 rows in a batch |
| Compute charged when the checks ended | 720 RPU-seconds, about $0.08 for both warehouses |

Aurora's automatic snapshot can stay listed for a minute or two after the cluster is gone. It then
disappears without help.

## Worth remembering

- **Federated query reads live data, data sharing shares live data, zero-ETL copies it.** A federated
  query loads the operational database every time it runs. Data sharing uses the compute of the consumer
  and the storage of the producer.
- **A private Aurora needs a network path.** This project turns on enhanced VPC routing for the producer,
  so that its connections start inside the VPC. With it, Redshift Serverless needs three availability
  zones instead of two, and it has to reach Secrets Manager through the VPC too: by an interface endpoint
  or a NAT gateway. AWS only says that routing is needed in some networks, so a setup without it may work.
- **The external schema takes a secret, not a password.** The secret has the keys `username` and
  `password`, and the IAM role of Redshift must be allowed to read it.
- **Aurora PostgreSQL 17 refuses connections without TLS** by default. Older versions accept them.
- **Federated queries could not sign in with SCRAM**, the default password check of PostgreSQL. In the run
  of 2026-12-28 Redshift answered "authentication method 10 not supported". The demo tries SCRAM first and
  falls back to MD5 for this one user, whose connection is encrypted with TLS.
- **`GRANT` on a datashare cannot run inside a transaction**, so the demo sends these statements one by one.
- **AWS refuses to create two workgroups in the same subnets at the same time.** Terraform does that by
  default, so here the consumer waits for the producer.
- **Adding a schema to a datashare adds no tables.** Add them too, or set `INCLUDENEW` for future ones.
- **Datashares can allow writes now.** They are read-only unless the producer grants more. Older course
  material says always read-only.
- **In one account, both sides of a datashare must be encrypted or both not.** Between accounts, both must
  be encrypted. Provisioned clusters need RA3 or newer nodes, not DC2.
- **A Lambda UDF gets many rows per call** and must return as many results in the same order. A row can be
  sent twice, so the function should have no side effects.
- **Everyone may run a new Lambda UDF.** `EXECUTE` is granted to PUBLIC until you revoke it. Creating one
  needs `USAGE ON LANGUAGE EXFUNC`.
- **Python UDFs are gone.** Support ended after June 30, 2026, and Lambda UDFs are the replacement.

## Not covered

| Topic | Reason |
|---|---|
| Zero-ETL integration | Copies continuously, and the first copy alone takes long |
| Sharing with other accounts or Regions | Needs a second account, or costs data transfer |
| Writing through a datashare | The demo shows the default, which is read-only |
| Lake Formation and AWS Data Exchange datashares | Governance is a topic of its own |
| Federated queries to MySQL | Works the same way, with `FROM MYSQL` |

## Cost

An estimated $0.40 or less per run. Prices are for `us-east-1`.

| Item | Price | One run |
|---|---|---|
| Two warehouses, about 5 to 12 minutes of queries in total | $1.50 an hour each at 4 RPU, only while active | $0.13 to $0.30 |
| Aurora, at most 1 ACU, about 30 minutes | $0.12 per ACU-hour | $0.06 |
| Secrets Manager endpoint, one zone | $0.01 for each started hour | $0.01 |
| Four secrets, Lambda, logs, storage, Data APIs | | under $0.01 |

The endpoint is the only thing here that costs money for just existing. The Lambda function needs none,
because the consumer does not use enhanced VPC routing.

Each warehouse refuses queries after 2 RPU-hours ($0.75), so both together cannot cost more than about
$1.50 for a deployment. Left deployed but unused, Redshift and Aurora stop charging for compute, and the
endpoint still costs $0.24 a day.

Nothing should be left behind except `AWSServiceRoleForRedshift` and `AWSServiceRoleForRDS`, two free
roles that AWS creates in an account the first time these services are used.
