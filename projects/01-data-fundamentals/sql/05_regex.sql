-- Match a pattern and extract part of it: SKUs that start with G and end in an even digit.
SELECT
    regexp_extract(sku, '^([A-Z]{3})-', 1) AS prefix,
    count(*)                               AS products
FROM products
WHERE regexp_matches(sku, '^G[A-Z]{2}-[0-9]*[02468]$')
GROUP BY prefix
ORDER BY prefix;
