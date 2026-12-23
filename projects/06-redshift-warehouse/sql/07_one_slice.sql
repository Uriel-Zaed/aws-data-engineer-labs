-- All rows on one slice, because they have the same key. A bad design, but it fills many blocks.
create table ${table} (
    one smallint, sold_at timestamp encode raw, amount_cents bigint
) distkey (one) ${sort};
insert into ${table} select 1, sold_at, amount_cents from sales_even;
