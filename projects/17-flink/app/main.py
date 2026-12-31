"""The Flink application: orders per minute, from one Kinesis stream to another.

Python only submits the SQL. After that, Flink runs it without end, in Java.
"""

import json
import os
from pathlib import Path

from pyflink.table import EnvironmentSettings, TableEnvironment

PROPERTIES = Path(os.environ.get("PROPERTIES", "/etc/flink/application_properties.json"))

# The watermark says how far the time has got: 30 seconds behind the latest order. Flink goes by
# the time in the order, not by the clock, so it makes no difference when the order arrives.
# Flink silently drops an order without a time, so such an order gets the year 1970.
ORDERS = """
CREATE TEMPORARY TABLE orders (
    order_id   STRING,
    category   STRING,
    cents      BIGINT,
    ordered_at TIMESTAMP_LTZ(3),
    event_time AS COALESCE(ordered_at, TO_TIMESTAMP_LTZ(0, 3)),
    WATERMARK FOR event_time AS event_time - INTERVAL '30' SECOND
) WITH (
    'connector' = 'kinesis',
    'stream.arn' = '{orders}',
    'aws.region' = '{region}',
    'source.init.position' = 'TRIM_HORIZON',
    'format' = 'json',
    'json.timestamp-format.standard' = 'ISO-8601',
    'json.ignore-parse-errors' = 'true'{extra}
)"""

RESULTS = """
CREATE TEMPORARY TABLE results (
    kind     STRING,
    `minute` TIMESTAMP_LTZ(3),
    category STRING,
    orders   BIGINT,
    cents    BIGINT,
    order_id STRING
) WITH (
    'connector' = 'kinesis',
    'stream.arn' = '{results}',
    'aws.region' = '{region}',
    'sink.flush-buffer.timeout' = '1000',
    'format' = 'json',
    'json.timestamp-format.standard' = 'ISO-8601'{extra}
)"""

# Flink writes a minute once, when the watermark has passed its end. Kinesis can deliver an order
# twice, so only the first copy counts. Flink forgets the ids of a minute when the minute is over.
COUNTS = """
INSERT INTO results
SELECT 'count', window_start, category, COUNT(*), SUM(cents), CAST(NULL AS STRING)
FROM (
    SELECT *, ROW_NUMBER() OVER (
        PARTITION BY window_start, window_end, order_id ORDER BY event_time) AS copy
    FROM TABLE(TUMBLE(TABLE orders, DESCRIPTOR(event_time), INTERVAL '1' MINUTE))
)
WHERE copy = 1 AND ordered_at IS NOT NULL
GROUP BY window_start, window_end, category"""

# The counts silently leave out an order whose minute is already over. This finds it, and also the
# orders without a time. A minute is over when the watermark reaches its last millisecond.
LATE = """
INSERT INTO results
SELECT IF(ordered_at IS NULL, 'no time', 'late'), FLOOR(ordered_at TO MINUTE), category,
    CAST(1 AS BIGINT), cents, order_id
FROM orders
WHERE ordered_at IS NULL
   OR FLOOR(ordered_at TO MINUTE) + INTERVAL '59.999' SECOND <= CURRENT_WATERMARK(event_time)"""


def settings() -> dict[str, str]:
    """The properties that Terraform gave to the application."""
    groups = {g["PropertyGroupId"]: g["PropertyMap"] for g in json.loads(PROPERTIES.read_text())}
    return groups["streams"]


def start(env: TableEnvironment, orders: str, results: str, region: str, extra: str = ""):
    """Submit both queries as one job, so that they read the stream only once."""
    env.get_config().set("table.local-time-zone", "UTC")
    for table in (ORDERS, RESULTS):
        env.execute_sql(table.format(orders=orders, results=results, region=region, extra=extra))
    job = env.create_statement_set()
    job.add_insert_sql(COUNTS)
    job.add_insert_sql(LATE)
    return job.execute()


if __name__ == "__main__":
    start(TableEnvironment.create(EnvironmentSettings.in_streaming_mode()), **settings())
