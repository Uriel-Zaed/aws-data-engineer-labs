-- The definitions go to the Glue Data Catalog and the data stays in S3.
create external schema if not exists lake
from data catalog database '${glue_database}' iam_role '${role}';
drop table if exists lake.sales;
create external table lake.sales (
    sale_id bigint, product_id bigint, quantity bigint, amount_cents bigint
)
partitioned by (sale_month varchar(7))
stored as parquet
location 's3://${bucket}/export/sales/';
alter table lake.sales add if not exists ${partitions};
