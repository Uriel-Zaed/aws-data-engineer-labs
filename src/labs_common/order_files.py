"""CSV files with orders, good and bad, for the projects that clean them (09 and 10)."""

import pandas as pd

HEADER = "order_id,customer_id,ordered_at,status,total_cents"
MESSY_KEY = "incoming/orders/late orders+fixes.csv"  # a space and a plus are encoded in events
BROKEN_KEY = "incoming/orders/broken.csv"
BROKEN = (
    b"order_id;customer_id;ordered_at;status;total_cents\n1;2;2026-01-01 10:00:00;shipped;500\n"
)

# What arrives in a messy file, and what should happen to it: a clean row or a reason.
MESSY = [
    ("900001,7,2026-05-01 10:00:00,shipped,1500", ("shipped", "2026-05-01 10:00:00", 1500)),
    ("900002, 7 ,2026-05-01 10:00:00, Shipped ,1500", ("shipped", "2026-05-01 10:00:00", 1500)),
    ("900003,8,2026-05-01T12:00:00+02:00,pending,0", ("pending", "2026-05-01 10:00:00", 0)),
    ("900004,,2026-05-01 10:00:00,shipped,1500", "customer_id is not a whole number"),
    ("900005,8,2026-05-01 10:00:00,shipped,-5", "total_cents is not a whole number"),
    ("900006,8,2026-05-01 10:00:00,teleported,100", "unknown status"),
    ("900007,8,2026-02-30 10:00:00,shipped,100", "ordered_at is not a date and time"),
    ("900008,8,2026-05-01,shipped,100", "ordered_at is not a date and time"),
    ("900009,8,2026-05-01 10:00:00,shipped", "expected 5 fields, found 4"),
    ("900001,9,2026-05-02 10:00:00,shipped,1", "duplicate order_id"),
]


def messy_file() -> bytes:
    return "\n".join([HEADER, *(line for line, _ in MESSY), ""]).encode()


def split(orders: pd.DataFrame, files: int) -> dict[str, bytes]:
    """The orders as several CSV files, the way a shop would send them over the day."""
    size = -(-len(orders) // files)
    parts = (orders.iloc[start : start + size] for start in range(0, len(orders), size))
    return {
        f"incoming/orders/part-{number:02d}.csv": part.to_csv(index=False).encode()
        for number, part in enumerate(parts, start=1)
    }
