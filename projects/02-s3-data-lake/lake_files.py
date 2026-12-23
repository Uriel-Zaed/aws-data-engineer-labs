"""Turn the store tables into the Parquet files of the lake."""

import io

import pandas as pd

from labs_common.store import Store


def to_parquet(table: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    table.to_parquet(buffer, index=False, compression="snappy")
    return buffer.getvalue()


def raw_files(store: Store) -> dict[str, bytes]:
    """raw/: each table as it arrived, one file per table."""
    return {
        f"raw/{name}/{name}.parquet": to_parquet(table) for name, table in store.tables().items()
    }


def curated_files(orders: pd.DataFrame) -> dict[str, bytes]:
    """curated/: orders split by month in Hive style, so queries can skip whole folders.

    The partition columns live in the path and are not repeated inside the files.
    """
    when = orders["ordered_at"].dt
    return {
        f"curated/orders/year={year}/month={month:02d}/orders.parquet": to_parquet(part)
        for (year, month), part in orders.groupby([when.year, when.month])
    }
