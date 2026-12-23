-- Every order ${copies} times, with new ids. Each copy moves along the half year and wraps around.
insert into orders
select
    o.order_id + c.n * ${base_orders},
    o.customer_id,
    timestamp '2026-01-01 00:00:00' + interval '1 second' * (
        (extract(epoch from o.ordered_at)::bigint - ${start_epoch} + c.n * ${shift}) % ${period}
    )::int,
    o.status,
    o.total_cents
from stage_orders o
cross join (select order_id - 1 as n from stage_orders where order_id <= ${copies}) c;
