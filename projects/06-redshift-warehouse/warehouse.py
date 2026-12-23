"""The parts of the warehouse demo that need no AWS: files, SQL, expected results, plan reading."""

import io
import re
from dataclasses import dataclass
from pathlib import Path
from string import Template

import numpy as np
import pandas as pd

from labs_common.store import SECONDS, START, Store

SQL_DIR = Path(__file__).parent / "sql"

COPIES = 100  # Redshift multiplies the uploaded data by this
SHIFT = SECONDS // COPIES  # so the copies are spread evenly over the half year
DAY = "2026-03-10"
MONTHS = [f"2026-{month:02d}" for month in range(1, 7)]

JOIN_ORDERS = """
select count(*) as lines, sum(s.amount_cents) as cents
from {sales} s join orders o on o.order_id = s.order_id
where o.status = 'cancelled'"""

BY_CATEGORY = """
select p.category, sum(s.amount_cents) as cents
from {sales} s join {products} p on p.product_id = s.product_id
group by p.category"""

ONE_DAY = f"""
select count(*) as lines, sum(amount_cents) as cents
from {{sales}}
where sold_at >= '{DAY}' and sold_at < '{pd.Timestamp(DAY) + pd.Timedelta(days=1):%Y-%m-%d}'"""

BY_MONTH = """
select date_trunc('month', sold_at) as sale_month, count(*) as lines, sum(amount_cents) as cents
from sales group by 1"""

# Billions of row combinations, only there to be cancelled.
ENDLESS = """
select sum(s.amount_cents % (p.price_cents + q.price_cents)) as nonsense
from sales_even s cross join products p cross join products q"""


# Files


def to_parquet(table: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    # Redshift reads microseconds, but not the nanoseconds that pandas may use.
    table.to_parquet(buffer, index=False, compression="snappy", coerce_timestamps="us")
    return buffer.getvalue()


def files_to_load(store: Store, parts: int = 4) -> dict[str, bytes]:
    products = to_parquet(store.products)
    size = -(-len(store.order_items) // parts)
    items = {
        f"raw/items/part-{n}.parquet": to_parquet(store.order_items[n * size : (n + 1) * size])
        for n in range(parts)
    }
    return items | {
        "raw/orders/orders.parquet": to_parquet(store.orders),
        "raw/products/products.parquet": products,
        "private/products/products.parquet": products,  # the role may not read this one
        "raw/prices/prices.csv": b"1,250\n2,990\n3,free\n4,1200\n",  # line 3 is not a number
    }


# SQL


def statements(name: str, **values) -> list[str]:
    """Read a file from sql/, fill in ${placeholders} and split it into statements."""
    for key, value in values.items():
        if key != "partitions" and not re.fullmatch(r"[\w:/.+=@,-]+", str(value)):
            raise ValueError(f"unsafe value for {key}: {value!r}")
    text = Template((SQL_DIR / f"{name}.sql").read_text()).substitute(values)
    text = re.sub(r"^\s*--.*\n", "", text, flags=re.MULTILINE)
    return [part.strip() for part in text.split(";") if part.strip()]


def generation_values(store: Store) -> dict[str, int]:
    """The numbers that the generating SQL needs."""
    return {
        "copies": COPIES,
        "base_orders": len(store.orders),
        "start_epoch": int(START.astype("int64")),
        "shift": SHIFT,
        "period": SECONDS,
    }


def partitions(bucket: str) -> str:
    """The PARTITION clauses that register each month's folder."""
    return "\n".join(
        f"partition (sale_month='{month}') location 's3://{bucket}/export/sales/sale_month={month}/'"
        for month in MONTHS
    )


# Expected results, calculated from the source data without Redshift


@dataclass(frozen=True)
class Expected:
    orders: int
    sales: int
    cents: int
    cancelled: dict[str, int]
    day: dict[str, int]
    wholesale_sales: int
    cents_by_category: dict[str, int]


def expected(store: Store) -> Expected:
    lines = store.order_items.merge(store.orders, on="order_id").merge(store.products)
    lines["cents"] = lines["quantity"] * lines["unit_price_cents"]
    cancelled = lines[lines["status"] == "cancelled"]

    seconds = (lines["ordered_at"].to_numpy() - START).astype("timedelta64[s]").astype("int64")
    first = int((np.datetime64(DAY, "s") - START).astype("int64"))
    count = cents = 0
    for copy in range(COPIES):
        moved = (seconds + copy * SHIFT) % SECONDS
        inside = (moved >= first) & (moved < first + 24 * 60 * 60)
        count += int(inside.sum())
        cents += int(lines["cents"].to_numpy()[inside].sum())

    return Expected(
        orders=len(store.orders) * COPIES,
        sales=len(lines) * COPIES,
        cents=int(lines["cents"].sum()) * COPIES,
        cancelled={
            "lines": len(cancelled) * COPIES,
            "cents": int(cancelled["cents"].sum()) * COPIES,
        },
        day={"lines": count, "cents": cents},
        wholesale_sales=int((lines["customer_id"] == 1).sum()) * COPIES,
        cents_by_category={
            name: int(total) * COPIES
            for name, total in lines.groupby("category")["cents"].sum().items()
        },
    )


# Reading plans and metrics


def join_labels(plan: str) -> list[str]:
    """How each join in an EXPLAIN plan moves its rows, such as DS_BCAST_INNER."""
    return re.findall(r"\bDS_[A-Z_]+", plan)


def moves_rows(plan: str) -> bool:
    """True if any join has to send rows to other slices."""
    labels = join_labels(plan)
    if not labels:
        raise ValueError(f"no join in this plan:\n{plan}")
    return any(label not in ("DS_DIST_NONE", "DS_DIST_ALL_NONE") for label in labels)


def rows_moved(steps: list[dict]) -> int:
    """Rows that a finished query sent between slices."""
    moves = [s for s in steps if s["step"] in ("broadcast", "distribute")]
    return sum(max(s["input_rows"] or 0, s["output_rows"] or 0) for s in moves)


def scanned(steps: list[dict], column: str = "input_rows") -> int:
    """Rows (or blocks) read from stored tables, before any WHERE. Scans of temporary results
    have no table name."""
    scans = [s for s in steps if s["step"] == "scan" and s["table_name"]]
    if not scans:
        raise ValueError(f"no table scan in these steps: {steps}")
    return sum(s[column] or 0 for s in scans)
