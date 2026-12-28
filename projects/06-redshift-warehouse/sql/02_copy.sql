copy stage_orders from 's3://${bucket}/raw/orders/' iam_role '${role}' format as parquet;
-- Several files: the slices load them in parallel.
copy stage_items from 's3://${bucket}/raw/items/' iam_role '${role}' format as parquet;
copy products from 's3://${bucket}/raw/products/' iam_role '${role}' format as parquet;
