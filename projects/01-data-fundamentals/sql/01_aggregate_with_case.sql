-- CASE inside an aggregate: several conditional totals from a single scan.
SELECT
    count(*)                                            AS orders,
    sum(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END) AS delivered,
    sum(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled,
    round(100.0 * sum(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) / count(*), 2)
                                                        AS cancelled_pct
FROM orders;
