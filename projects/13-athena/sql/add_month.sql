-- Add one new month to the totals without reading the old months again.
-- Not safe to repeat: a second run would count the month twice.
MERGE INTO product_views AS totals
USING (
    SELECT product_id, count(*) AS views
    FROM clicks_projected
    WHERE event = 'view' AND month = '{month}'
    GROUP BY product_id
) AS added
ON totals.product_id = added.product_id
WHEN MATCHED THEN UPDATE SET views = totals.views + added.views
WHEN NOT MATCHED THEN INSERT (product_id, views) VALUES (added.product_id, added.views)
