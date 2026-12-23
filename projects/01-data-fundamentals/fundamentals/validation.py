"""Data quality checks, and a broken copy of the data to prove that they work."""

from dataclasses import replace

import pandas as pd

from labs_common.store import STATUSES, Store


def check(store: Store) -> pd.DataFrame:
    """Count the rows that break each rule."""
    customers, orders, items = store.customers, store.orders, store.order_items
    item_totals = (items["quantity"] * items["unit_price_cents"]).groupby(items["order_id"]).sum()
    expected = orders["order_id"].map(item_totals)

    failures = {
        ("completeness", "customer email is present"): customers["email"].isna(),
        ("uniqueness", "order_id is unique"): orders["order_id"].duplicated(),
        ("validity", "order status is known"): ~orders["status"].isin(STATUSES),
        ("integrity", "order has an existing customer"): ~orders["customer_id"].isin(
            customers["customer_id"]
        ),
        ("consistency", "order total equals its items"): orders["total_cents"] != expected,
    }
    return pd.DataFrame(
        [
            {"dimension": dimension, "rule": rule, "bad_rows": int(bad.sum())}
            for (dimension, rule), bad in failures.items()
        ]
    )


def corrupt(store: Store) -> Store:
    """Return a copy with one known problem per rule. The input is left unchanged."""
    customers, orders = store.customers.copy(), store.orders.copy()
    customers.loc[0:2, "email"] = None  # 3 missing emails
    orders.loc[10:13, "status"] = "teleported"  # 4 unknown statuses
    orders.loc[20:21, "customer_id"] = -1  # 2 orders without a customer
    orders.loc[30:34, "total_cents"] += 1  # 5 wrong totals
    orders = pd.concat([orders, orders.iloc[[50]]], ignore_index=True)  # 1 duplicate
    return replace(store, customers=customers, orders=orders)
