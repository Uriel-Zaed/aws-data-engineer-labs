"""Show a hot partition, then fix it with key salting."""

import zlib

import numpy as np
import pandas as pd


def partition_of(key: str, partitions: int) -> int:
    """Stable hash partitioning. Python's own hash() changes between runs."""
    return zlib.crc32(key.encode()) % partitions


def partition_sizes(keys: pd.Series, partitions: int) -> np.ndarray:
    assigned = keys.map({k: partition_of(k, partitions) for k in keys.unique()})
    return np.bincount(assigned, minlength=partitions)


def imbalance(sizes: np.ndarray) -> float:
    """Largest partition divided by the average. 1.0 is perfectly even."""
    return float(sizes.max() / sizes.mean())


def salt(keys: pd.Series, salts: int) -> pd.Series:
    """Append a rotating suffix, so one hot key becomes several keys."""
    suffix = pd.Series(np.arange(len(keys)) % salts, index=keys.index).astype(str)
    return keys + "#" + suffix


def salted_totals(orders: pd.DataFrame, salts: int) -> pd.Series:
    """Sum per customer in two steps: per salted key, then per original key.

    The second step is the price of salting: readers have to combine the pieces again.
    """
    key = orders["customer_id"].astype(str)
    partial = orders.groupby(salt(key, salts))["total_cents"].sum()
    totals = partial.groupby(partial.index.str.split("#").str[0]).sum()
    totals.index = totals.index.astype(int)
    return totals.sort_index()


def compare(orders: pd.DataFrame, partitions: int = 8, salts: int = 32) -> pd.DataFrame:
    keys = orders["customer_id"].astype(str)
    rows = []
    for name, k in [("customer_id", keys), (f"customer_id + {salts} salts", salt(keys, salts))]:
        sizes = partition_sizes(k, partitions)
        rows.append(
            {
                "partition_key": name,
                "largest_partition": int(sizes.max()),
                "smallest_partition": int(sizes.min()),
                "largest_vs_average": round(imbalance(sizes), 2),
            }
        )
    return pd.DataFrame(rows)
