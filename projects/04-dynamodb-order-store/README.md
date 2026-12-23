# 04 · DynamoDB order store

An order table designed around the questions the shop asks, with checks on what each question costs.

| Question | How it is answered |
|---|---|
| A customer's orders, by date | Table: `customer_id` + `order_key` (date and order number) |
| A customer's largest orders | LSI `by-total`: `customer_id` + `total_cents` |
| All open orders | GSI `open-orders`: `open_status` + `order_key` |

```bash
make plan P=04   # preview
make demo P=04   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| Capacity units | Our formulas match the units that DynamoDB reports |
| Query and Scan | Both find the same orders, and the read units are compared |
| Filters | A filter returns fewer items but uses the same read units |
| LSI and GSI | Both return the right orders, and the GSI refuses strongly consistent reads |
| Sparse index | An order leaves the GSI when it is no longer open |
| Conditional write | An existing order cannot be overwritten by accident |
| Atomic counter | 50 parallel updates give exactly 50 |
| PartiQL | SQL returns the same orders as Query |
| TTL | Expired items are hidden by a filter. The deletion itself is not waited for |
| Streams | A change arrives with the old and the new version of the item |
| Fine-grained access | A shopper reads only their own orders, and not the internal column |
| Throttling | A table with 1 WCU soon refuses writes of a 100 KB item |

The capacity formulas are in [capacity.py](capacity.py), and [the tests](../../tests/test_04_order_store.py)
include worked examples. The operations in [order_store.py](order_store.py) are also tested locally with
`moto`, which imitates DynamoDB.

## Result

Run on 2026-12-23 in `us-east-1`: all 24 checks passed. Deploying, testing and destroying took
1.5 minutes in total, and nothing was left running.

| Finding one customer's 13 orders among 2,000 | Read units |
|---|---|
| Query | 0.5 |
| Scan | 23.5 |

The Scan cost 47 times more here, and the gap grows with the table: a Scan always reads everything.

In the throttling test, the first 100 KB write (100 units) was accepted and the second was refused.

## Worth remembering

- **Start from the questions, not the data.** Keys cannot be changed later, and an LSI can only be added
  when the table is created. A GSI can be added at any time.
- **Round up per item, then multiply.** Writes count per 1 KB and reads per 4 KB. Eventually consistent
  reads cost half, and transactions cost double.
- **Filters do not save money.** They run after the data has been read.
- **Hot keys:** one customer places about 25% of these orders, so one partition key gets 25% of the
  writes. [Project 01](../01-data-fundamentals) shows the same problem and how salting spreads it out.
- **A throttled GSI also throttles writes to the table**, so its partition key matters too.
  `open_status` has only two values, which is fine here but would be a hot key at scale.

Not covered: DAX and global tables, because they cost more, and backups, which are part of project 08.

## Cost

An estimated $0.02 or less per run. Both tables have a limit on how much capacity they can use.
