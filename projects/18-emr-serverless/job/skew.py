"""The Spark job: join orders with customers in four ways, and see how the work is spread.

spark-submit skew.py <input folder> <output folder> <hashes per order>
"""

import json
import sys
import time

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

PARTITIONS = 24  # two for each of the 12 cores
SALTS = 24

OFF = {
    "spark.sql.adaptive.enabled": "false",
    "spark.sql.autoBroadcastJoinThreshold": "-1",
    "spark.sql.shuffle.partitions": str(PARTITIONS),
}
# By default Spark only splits a partition of more than 256 MB. Ours are far smaller.
ADAPTIVE = OFF | {
    "spark.sql.adaptive.enabled": "true",
    "spark.sql.adaptive.coalescePartitions.enabled": "false",
    "spark.sql.adaptive.skewJoin.enabled": "true",
    "spark.sql.adaptive.skewJoin.skewedPartitionFactor": "2",
    "spark.sql.adaptive.skewJoin.skewedPartitionThresholdInBytes": "256KB",
    "spark.sql.adaptive.advisoryPartitionSizeInBytes": "256KB",
}


def plain(orders: DataFrame, customers: DataFrame) -> DataFrame:
    """All orders of a customer go to the same partition, however many there are."""
    return orders.join(customers, "customer_id")


def salted(orders: DataFrame, customers: DataFrame) -> DataFrame:
    """Give the orders of a busy customer a number, the salt, and make it part of the key.

    A copy of the customer has to wait behind every salt. The salt comes from the order, not from
    rand(): if Spark has to repeat a task, a random salt could lose orders or count them twice.
    """
    limit = orders.count() / PARTITIONS  # more than this is too much for one partition
    counts = orders.groupBy("customer_id").count()
    busy = [row.customer_id for row in counts.where(F.col("count") > limit).collect()]
    is_busy = F.col("customer_id").isin(busy)
    salt = F.when(is_busy, F.pmod(F.xxhash64("order_id"), F.lit(SALTS))).otherwise(0)
    salts = F.when(is_busy, F.sequence(F.lit(0), F.lit(SALTS - 1))).otherwise(F.array(F.lit(0)))
    return orders.withColumn("salt", salt.cast("int")).join(
        customers.withColumn("salt", F.explode(salts)), ["customer_id", "salt"]
    )


def broadcast(orders: DataFrame, customers: DataFrame) -> DataFrame:
    """Every worker gets all customers, so the orders can stay where they are."""
    return orders.join(F.broadcast(customers), "customer_id")


WAYS = {
    "plain": (plain, OFF),
    "salted": (salted, OFF),
    "adaptive": (plain, ADAPTIVE),
    "broadcast": (broadcast, OFF),
}


def score(joined: DataFrame, hashes: int) -> DataFrame:
    """Some work for every order that takes a while, such as a fraud check."""
    start = F.concat_ws("|", "order_id", "country")
    result = F.aggregate(
        F.sequence(F.lit(1), F.lit(hashes)), start, lambda text, _: F.sha2(text, 256)
    )
    return joined.withColumn("suspicious", F.substring(result, 1, 2) == "00")


def measure(joined: DataFrame, hashes: int) -> dict:
    """Do the work, and count for each partition what it had to do."""
    start = time.monotonic()
    rows = (
        score(joined, hashes)
        .groupBy(F.spark_partition_id().alias("partition"), "country")
        .agg(
            F.count("*").alias("orders"),
            F.sum("total_cents").alias("cents"),
            F.sum(F.col("suspicious").cast("int")).alias("suspicious"),
        )
        .collect()
    )
    seconds = time.monotonic() - start
    partitions, countries = {}, {}
    for row in rows:
        partitions[row.partition] = partitions.get(row.partition, 0) + row.orders
        total = countries.setdefault(row.country, [0, 0, 0])
        for n, value in enumerate((row.orders, row.cents, row.suspicious)):
            total[n] += value
    return {
        "seconds": round(seconds, 1),
        "partitions": sorted(partitions.values(), reverse=True),
        "countries": countries,
    }


def run(spark: SparkSession, source: str, hashes: int) -> dict:
    customers = spark.read.parquet(f"{source}/customers").select("customer_id", "country")
    orders = (
        spark.read.parquet(f"{source}/orders")
        .select("order_id", "customer_id", "total_cents")
        .repartition(PARTITIONS)
        .cache()
    )
    report = {"spark": spark.version, "orders": orders.count(), "customers": customers.count()}
    measure(broadcast(orders, customers), 1)  # not counted: the first run is always slower
    for name, (join, settings) in WAYS.items():
        for key, value in settings.items():
            spark.conf.set(key, value)
        start = time.monotonic()
        report[name] = measure(join(orders, customers), hashes)
        report[name]["seconds"] = round(time.monotonic() - start, 1)  # with the search for salts
        print(name, report[name]["seconds"], report[name]["partitions"], flush=True)
    return report


if __name__ == "__main__":
    source, target, hashes = sys.argv[1:]
    session = SparkSession.builder.appName("skew").getOrCreate()
    report = run(session, source, int(hashes))
    session.createDataFrame([(json.dumps(report),)], ["value"]).coalesce(1).write.mode(
        "overwrite"
    ).text(target)
    session.stop()
