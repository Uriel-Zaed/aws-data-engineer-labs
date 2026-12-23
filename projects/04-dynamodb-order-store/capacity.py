"""The capacity unit formulas. DynamoDB rounds every item up, then multiplies."""

from math import ceil

KB = 1024


def write_units(item_bytes: int, transactional: bool = False) -> int:
    """1 unit per KB, rounded up. Transactions cost double."""
    return ceil(item_bytes / KB) * (2 if transactional else 1)


def read_units(item_bytes: int, strong: bool = False) -> float:
    """1 unit per 4 KB, rounded up, for a strong read. Eventually consistent reads cost half."""
    return ceil(item_bytes / (4 * KB)) * (1 if strong else 0.5)


def provisioned_wcu(items_per_second: float, item_bytes: int) -> int:
    """The WCU to provision for a steady stream of writes."""
    return ceil(items_per_second * write_units(item_bytes))


def provisioned_rcu(items_per_second: float, item_bytes: int, strong: bool = False) -> int:
    """The RCU to provision for a steady stream of reads."""
    return ceil(items_per_second * read_units(item_bytes, strong))
