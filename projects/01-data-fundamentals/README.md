# 01 · Data fundamentals

The concepts behind every later project, shown on a small dataset. Runs locally and costs nothing.

```bash
make demo P=01
```

| Part | Question | Code |
|---|---|---|
| File formats | What does a columnar format gain? | [formats.py](fundamentals/formats.py) |
| Sampling | Which sample represents small groups best? | [sampling.py](fundamentals/sampling.py) |
| Skew | What does one hot key do to partitions? | [skew.py](fundamentals/skew.py) |
| Validation | Do the checks catch broken data? | [validation.py](fundamentals/validation.py) |
| SQL | CASE, grouping, pivot, joins, regex | [sql/](sql) |

## Results

**File formats**, 200,000 clicks:

| Format | Size | Layout |
|---|---|---|
| JSON Lines | 20.98 MB | Row, text |
| CSV | 7.98 MB | Row, text |
| Parquet (snappy) | 2.93 MB | Column, binary |
| Avro (deflate) | 1.86 MB | Row, binary |

Avro is smallest here because deflate compresses harder than snappy, so this is not a pure comparison
of layouts. Parquet's advantage is reading only the columns it needs: on my laptop one column took
0.3 ms and all five took 3.2 ms. Athena and Redshift Spectrum benefit from the same property. The demo
prints read times for the other formats too, but those mostly compare Python libraries.

**Sampling** 10% of 2,000 customers, average error in the country shares:

| Method | Error (percentage points) |
|---|---|
| Random | 3.75 |
| Systematic | 2.94 |
| Stratified | 0.25 |

**Skew**, 20,000 orders over 8 partitions:

| Partition key | Largest partition | Largest vs. average |
|---|---|---|
| `customer_id` | 6,859 | 2.74x |
| `customer_id` + 32 salts | 2,694 | 1.08x |

Salting spreads the wholesale customer over several partitions. The cost is a second aggregation step
to put that customer's totals back together.

**Validation:** the demo breaks 15 rows in five known ways, and the tests confirm that each check
counts exactly the rows that were broken.
