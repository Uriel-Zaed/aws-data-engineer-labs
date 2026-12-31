"""The order files a shop sends: JSON, one order per line, with the usual surprises."""

import json

import pandas as pd

# Rows that must be rejected, and why.
WRONG = [
    ({"customer_id": None}, "customer_id is missing or not a number"),
    ({"ordered_at": "yesterday"}, "ordered_at is missing or not a time"),
    ({"status": "teleported"}, "unknown status"),
    ({"total_cents": "a lot"}, "total_cents is missing or not a number"),
    ({"total_cents": -5}, "total_cents is negative"),
]


def records(orders: pd.DataFrame) -> list[dict]:
    """Orders as plain values, the way they should look in the end."""
    times = orders["ordered_at"].dt.strftime("%Y-%m-%d %H:%M:%S")
    return orders.assign(ordered_at=times).to_dict("records")


def messy(orders: pd.DataFrame) -> bytes:
    """Good orders in an untidy form, wrong ones, and one that arrives twice."""
    lines = records(orders)
    for row in lines[::3]:  # some amounts are text, so the column has two types
        row["total_cents"] = str(row["total_cents"])
    for row in lines[::5]:
        row["status"] = f" {row['status'].upper()} "
    template = {
        "customer_id": 1,
        "ordered_at": "2026-01-01 10:00:00",
        "status": "shipped",
        "total_cents": 100,
    }
    wrong = [{"order_id": 900_000 + n, **template, **w} for n, (w, _) in enumerate(WRONG)]
    return to_json([*lines, *wrong, lines[0]])


def in_dollars(orders: pd.DataFrame) -> bytes:
    """Every row looks fine, but the amounts are dollars instead of cents."""
    return to_json([{**row, "total_cents": row["total_cents"] // 100} for row in records(orders)])


def to_json(rows: list[dict]) -> bytes:
    return "".join(json.dumps(row) + "\n" for row in rows).encode()
