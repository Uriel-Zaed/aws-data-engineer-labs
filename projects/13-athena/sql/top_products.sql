-- The most viewed products of one month. How much Athena reads for it depends on {source} and {month}.
SELECT product_id, count(*) AS views
FROM {source}
WHERE event = 'view' AND {month}
GROUP BY product_id
ORDER BY views DESC, product_id
LIMIT 10
