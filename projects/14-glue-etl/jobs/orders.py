"""Check orders with Spark. Knows nothing about Glue, so it also runs on a laptop.

Every row stays, and gets a column "problem": empty if the row is fine, otherwise the reason.
"""

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

TYPES = {
    "order_id": "bigint",
    "customer_id": "bigint",
    "ordered_at": "timestamp",
    "status": "string",
    "total_cents": "bigint",
}
STATUSES = ["delivered", "shipped", "pending", "cancelled"]


def check(raw: DataFrame) -> DataFrame:
    """Convert the columns to their types, and say what is wrong with each row."""
    missing = [F.lit(None).cast("string").alias(n) for n in TYPES if n not in raw.columns]
    # try_cast gives NULL for "abc". A plain cast would stop the whole job there.
    typed = raw.select("*", *missing).select(
        *(F.expr(f"try_cast(trim({name}) AS {kind})").alias(name) for name, kind in TYPES.items())
    )
    typed = typed.withColumn("status", F.lower("status"))

    problem = F.lit(None).cast("string")
    for wrong, reason in reversed(
        [
            (F.col("order_id").isNull(), "order_id is missing or not a number"),
            (F.col("customer_id").isNull(), "customer_id is missing or not a number"),
            (F.col("ordered_at").isNull(), "ordered_at is missing or not a time"),
            (F.col("status").isNull() | ~F.col("status").isin(STATUSES), "unknown status"),
            (F.col("total_cents").isNull(), "total_cents is missing or not a number"),
            (F.col("total_cents") < 0, "total_cents is negative"),
        ]
    ):
        problem = F.when(wrong, reason).otherwise(problem)
    checked = typed.withColumn("problem", problem)

    # Of several good rows with one order_id, the earliest wins.
    same_order = Window.partitionBy("order_id").orderBy(
        F.col("problem").isNotNull(), "ordered_at", "customer_id", "total_cents"
    )
    return (
        checked.withColumn("place", F.row_number().over(same_order))
        .withColumn(
            "problem",
            F.when(
                F.col("problem").isNull() & (F.col("place") > 1), "duplicate order_id"
            ).otherwise(F.col("problem")),
        )
        .drop("place")
        .withColumn("month", F.date_format("ordered_at", "yyyy-MM"))
    )


def good(checked: DataFrame) -> DataFrame:
    return checked.filter("problem IS NULL").drop("problem")


def rejected(checked: DataFrame) -> DataFrame:
    return checked.filter("problem IS NOT NULL").drop("month")
