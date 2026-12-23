-- The partition column goes into the folder names and not into the files.
unload ('select sale_id, product_id, quantity, amount_cents,
                to_char(sold_at, ''YYYY-MM'') as sale_month
         from sales')
to 's3://${bucket}/export/sales/'
iam_role '${role}'
format as parquet
partition by (sale_month)
cleanpath;
