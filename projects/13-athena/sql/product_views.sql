-- Totals per product up to a month, as an Iceberg table, because these rows will change.
CREATE TABLE product_views
WITH (
    table_type = 'ICEBERG',
    is_external = false,
    location = 's3://{bucket}/curated/product_views/'
)
AS SELECT product_id, count(*) AS views
FROM clicks_projected
WHERE event = 'view' AND month < '{month}'
GROUP BY product_id
