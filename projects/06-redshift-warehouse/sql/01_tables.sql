-- Start clean, so that the demo can run more than once.
drop table if exists stage_orders, stage_items, products, products_even, prices,
    orders, orders_by_customer, sales, sales_even, slice_sorted, slice_unsorted cascade;
drop user if exists analyst;
create user analyst password disable;

-- Raw data as it arrives. Without a distribution style, Redshift picks one (AUTO).
create table stage_orders (
    order_id bigint, customer_id bigint, ordered_at timestamp, status varchar(16), total_cents bigint
);
create table stage_items (
    order_item_id bigint, order_id bigint, product_id bigint, quantity bigint, unit_price_cents bigint
);
create table prices (product_id bigint, price_cents bigint);

-- A small dimension: a full copy on every node, or spread out for comparison.
create table products (
    product_id bigint, sku varchar(16), category varchar(16), price_cents bigint
) diststyle all;
create table products_even (
    product_id bigint, sku varchar(16), category varchar(16), price_cents bigint
) diststyle even;

-- Two large tables that are joined on order_id. The same key puts matching rows on the same slice.
create table orders (
    order_id bigint, customer_id bigint, ordered_at timestamp, status varchar(16), total_cents bigint
) distkey (order_id) sortkey (ordered_at);
create table sales (
    sale_id bigint, order_id bigint, customer_id bigint, product_id bigint,
    sold_at timestamp, quantity bigint, amount_cents bigint
) distkey (order_id) sortkey (sold_at);

-- The same sales without any design.
create table sales_even (
    sale_id bigint, order_id bigint, customer_id bigint, product_id bigint,
    sold_at timestamp, quantity bigint, amount_cents bigint
) diststyle even;
