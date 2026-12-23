"""A deterministic, fictional online store: the dataset every project uses.

The data is skewed on purpose. A few products are far more popular than the rest, and one
wholesale customer places a large share of the orders, as happens in real systems.
"""

from dataclasses import dataclass, fields

import numpy as np
import pandas as pd

COUNTRIES = ["US", "DE", "GB", "IL", "BR", "NZ"]
COUNTRY_WEIGHTS = [0.50, 0.20, 0.15, 0.08, 0.05, 0.02]
CATEGORIES = ["books", "games", "garden", "kitchen", "music", "sports"]
STATUSES = ["delivered", "shipped", "pending", "cancelled"]
STATUS_WEIGHTS = [0.80, 0.10, 0.06, 0.04]
CLICK_EVENTS = ["view", "add_to_cart", "checkout"]
CLICK_WEIGHTS = [0.80, 0.15, 0.05]

WHOLESALE_CUSTOMER_ID = 1
WHOLESALE_SHARE = 0.25
START = np.datetime64("2026-01-01T00:00:00", "s")
SECONDS = 180 * 24 * 60 * 60


@dataclass(frozen=True)
class Store:
    customers: pd.DataFrame
    products: pd.DataFrame
    orders: pd.DataFrame
    order_items: pd.DataFrame
    clicks: pd.DataFrame

    def tables(self) -> dict[str, pd.DataFrame]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def _popularity(n: int) -> np.ndarray:
    """Zipf-like weights: item 1 is the most popular."""
    weights = 1 / np.arange(1, n + 1)
    return weights / weights.sum()


def _timestamps(rng: np.random.Generator, n: int) -> np.ndarray:
    return START + np.sort(rng.integers(0, SECONDS, n)).astype("timedelta64[s]")


def generate(orders: int = 20_000, seed: int = 42) -> Store:
    """Build the store. The same arguments always give the same data."""
    if orders < 100:
        raise ValueError("orders must be at least 100")
    rng = np.random.default_rng(seed)
    n_customers = max(50, orders // 10)
    n_products = max(20, min(2_000, orders // 50))
    n_clicks = orders * 10

    customer_id = np.arange(1, n_customers + 1)
    customers = pd.DataFrame(
        {
            "customer_id": customer_id,
            "email": [f"customer{i}@example.com" for i in customer_id],
            "country": rng.choice(COUNTRIES, n_customers, p=COUNTRY_WEIGHTS),
        }
    )

    product_id = np.arange(1, n_products + 1)
    category = rng.choice(CATEGORIES, n_products)
    products = pd.DataFrame(
        {
            "product_id": product_id,
            "sku": [f"{c[:3].upper()}-{i:05d}" for c, i in zip(category, product_id, strict=True)],
            "category": category,
            "price_cents": rng.integers(300, 20_000, n_products),
        }
    )

    # The last 10% of customers never order, so outer joins have something to show.
    buyers = rng.integers(2, int(n_customers * 0.9) + 1, orders)
    is_wholesale = rng.random(orders) < WHOLESALE_SHARE
    order_id = np.arange(1, orders + 1)

    lines = rng.integers(1, 5, orders)
    item_order_id = np.repeat(order_id, lines)
    item_product = rng.choice(product_id, len(item_order_id), p=_popularity(n_products))
    order_items = pd.DataFrame(
        {
            "order_item_id": np.arange(1, len(item_order_id) + 1),
            "order_id": item_order_id,
            "product_id": item_product,
            "quantity": rng.integers(1, 4, len(item_order_id)),
            "unit_price_cents": products["price_cents"].to_numpy()[item_product - 1],
        }
    )
    line_total = order_items["quantity"] * order_items["unit_price_cents"]

    orders_df = pd.DataFrame(
        {
            "order_id": order_id,
            "customer_id": np.where(is_wholesale, WHOLESALE_CUSTOMER_ID, buyers),
            "ordered_at": _timestamps(rng, orders),
            "status": rng.choice(STATUSES, orders, p=STATUS_WEIGHTS),
            "total_cents": line_total.groupby(order_items["order_id"]).sum().to_numpy(),
        }
    )

    clicks = pd.DataFrame(
        {
            "click_id": np.arange(1, n_clicks + 1),
            "clicked_at": _timestamps(rng, n_clicks),
            "customer_id": rng.integers(1, n_customers + 1, n_clicks),
            "product_id": rng.choice(product_id, n_clicks, p=_popularity(n_products)),
            "event": rng.choice(CLICK_EVENTS, n_clicks, p=CLICK_WEIGHTS),
        }
    )
    return Store(customers, products, orders_df, order_items, clicks)
