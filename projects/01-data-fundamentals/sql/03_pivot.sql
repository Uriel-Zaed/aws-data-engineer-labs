-- Turn rows into columns. Conditional aggregation works in every SQL engine.
SELECT
    p.category,
    sum(CASE WHEN month(o.ordered_at) = 1 THEN i.quantity ELSE 0 END) AS jan,
    sum(CASE WHEN month(o.ordered_at) = 2 THEN i.quantity ELSE 0 END) AS feb,
    sum(CASE WHEN month(o.ordered_at) = 3 THEN i.quantity ELSE 0 END) AS mar
FROM order_items AS i
INNER JOIN orders AS o ON o.order_id = i.order_id
INNER JOIN products AS p ON p.product_id = i.product_id
GROUP BY p.category
ORDER BY p.category;
