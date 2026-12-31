-- CREATE TABLE AS SELECT (CTAS): write the result of a query as files, and define a table on them.
-- Partition columns come last. One statement can write at most 100 partitions.
CREATE TABLE clicks_parquet
WITH (
    format = 'PARQUET',
    write_compression = 'ZSTD',
    external_location = 's3://{bucket}/curated/clicks/',
    partitioned_by = ARRAY['month']
)
AS SELECT click_id, clicked_at, customer_id, product_id, event, month
FROM clicks_projected
