-- One row per order line, matching the copies in orders.
insert into ${table}
select
    i.order_item_id + c.n * ${base_items},
    i.order_id + c.n * ${base_orders},
    o.customer_id,
    i.product_id,
    timestamp '2026-01-01 00:00:00' + interval '1 second' * (
        (extract(epoch from o.ordered_at)::bigint - ${start_epoch} + c.n * ${shift}) % ${period}
    )::int,
    i.quantity,
    i.quantity * i.unit_price_cents
from stage_items i
join stage_orders o on o.order_id = i.order_id
cross join (select order_id - 1 as n from stage_orders where order_id <= ${copies}) c;
