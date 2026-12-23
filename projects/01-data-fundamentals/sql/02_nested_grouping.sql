-- Group by two columns and sort inside each group.
SELECT
    c.country,
    o.status,
    count(*) AS orders
FROM orders AS o
INNER JOIN customers AS c ON c.customer_id = o.customer_id
GROUP BY c.country, o.status
ORDER BY c.country, orders DESC, o.status;
