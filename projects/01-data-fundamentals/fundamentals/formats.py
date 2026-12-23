"""Compare CSV, JSON Lines, Avro and Parquet on the same rows."""

import io
import time
from collections.abc import Callable
from pathlib import Path

import fastavro
import pandas as pd
import pyarrow.parquet as pq

AVRO_SCHEMA = fastavro.parse_schema(
    {
        "type": "record",
        "name": "Click",
        "fields": [
            {"name": "click_id", "type": "long"},
            {"name": "clicked_at", "type": "string"},
            {"name": "customer_id", "type": "long"},
            {"name": "product_id", "type": "long"},
            {"name": "event", "type": "string"},
        ],
    }
)


def _best_ms(action: Callable[[], object], repeats: int = 3) -> float:
    """Fastest of a few runs, which is less noisy than the average."""
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        action()
        times.append((time.perf_counter() - start) * 1000)
    return min(times)


def _read_avro(path: Path) -> list:
    with path.open("rb") as f:
        return list(fastavro.reader(f))


def _avro_column(path: Path, column: str) -> list:
    # Avro stores whole rows, so every row is decoded even for one column.
    with path.open("rb") as f:
        return [row[column] for row in fastavro.reader(f)]


def compare(clicks: pd.DataFrame, folder: Path) -> pd.DataFrame:
    """Write the clicks in each format, then measure size and read speed."""
    folder.mkdir(parents=True, exist_ok=True)
    rows = clicks.assign(clicked_at=clicks["clicked_at"].dt.strftime("%Y-%m-%dT%H:%M:%S"))
    csv, jsonl = folder / "clicks.csv", folder / "clicks.jsonl"
    avro, parquet = folder / "clicks.avro", folder / "clicks.parquet"

    rows.to_csv(csv, index=False)
    rows.to_json(jsonl, orient="records", lines=True)
    with avro.open("wb") as f:
        fastavro.writer(f, AVRO_SCHEMA, rows.to_dict("records"), codec="deflate")
    rows.to_parquet(parquet, index=False, compression="snappy")

    readers = {
        "CSV": (csv, lambda: pd.read_csv(csv), lambda: pd.read_csv(csv, usecols=["product_id"])),
        "JSON Lines": (
            jsonl,
            lambda: pd.read_json(jsonl, lines=True),
            lambda: pd.read_json(jsonl, lines=True)["product_id"],
        ),
        "Avro (deflate)": (
            avro,
            lambda: _read_avro(avro),
            lambda: _avro_column(avro, "product_id"),
        ),
        "Parquet (snappy)": (
            parquet,
            lambda: pq.read_table(parquet),
            lambda: pq.read_table(parquet, columns=["product_id"]),
        ),
    }
    return pd.DataFrame(
        [
            {
                "format": name,
                "size_mb": round(path.stat().st_size / 1e6, 2),
                "read_all_ms": round(_best_ms(read_all), 1),
                "read_one_column_ms": round(_best_ms(read_one), 1),
            }
            for name, (path, read_all, read_one) in readers.items()
        ]
    )


def evolve_schema() -> list[dict]:
    """Read a record written with an old Avro schema using a newer one.

    Adding a field with a default is backward compatible: old files stay readable.
    """
    old = {
        "type": "record",
        "name": "Customer",
        "fields": [{"name": "customer_id", "type": "long"}],
    }
    new = {
        **old,
        "fields": [
            *old["fields"],
            {"name": "loyalty_tier", "type": "string", "default": "none"},
        ],
    }
    buffer = io.BytesIO()
    fastavro.writer(buffer, old, [{"customer_id": 7}])
    buffer.seek(0)
    return list(fastavro.reader(buffer, reader_schema=new))
