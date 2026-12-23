-- The same two tables joined five ways. Only the row counts differ.
-- Cancelled orders are kept out, and some customers never order, so each side has unmatched rows
-- once the customer list is limited to one country.
WITH us AS (SELECT customer_id FROM customers WHERE country = 'US'),
     good AS (SELECT order_id, customer_id FROM orders WHERE status <> 'cancelled')
SELECT 'inner' AS join_type, count(*) AS row_count FROM us INNER JOIN good USING (customer_id)
UNION ALL
SELECT 'left', count(*) FROM us LEFT JOIN good USING (customer_id)
UNION ALL
SELECT 'right', count(*) FROM us RIGHT JOIN good USING (customer_id)
UNION ALL
SELECT 'full', count(*) FROM us FULL JOIN good USING (customer_id)
UNION ALL
SELECT 'cross', count(*) FROM us CROSS JOIN good
ORDER BY row_count, join_type;
