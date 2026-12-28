"""Rebuild tables from the files that DMS writes to S3."""

from pathlib import Path

import duckdb

# The first column is the primary key. The email address of customers is left out by DMS.
TABLES = {
    "orders": {
        "order_id": "INTEGER",
        "customer_id": "INTEGER",
        "ordered_at": "TIMESTAMP",
        "status": "VARCHAR",
        "total_cents": "INTEGER",
    },
    "customers": {"customer_id": "INTEGER", "country": "VARCHAR"},
}
LATEST = (Path(__file__).parent / "latest.sql").read_text()


def rebuild(table: str, files: list[Path]) -> list[dict]:
    """The rows of a table as they are now, from all of its files in any order."""
    types = TABLES[table]
    columns = ", ".join(f"CAST({name} AS {kind}) AS {name}" for name, kind in types.items())
    sql = LATEST.format(key=next(iter(types)), columns=columns)
    with duckdb.connect(config={"TimeZone": "UTC"}) as db:
        rows = db.execute(sql, {"files": [str(file) for file in files]}).fetchall()
    return [dict(zip(types, row, strict=True)) for row in rows]


def operations(files: list[Path]) -> dict[str, int]:
    """How many inserts, updates and deletes the files hold."""
    source = "read_parquet($files, union_by_name = true)"
    sql = f"SELECT coalesce(Op, 'I'), count(*) FROM {source} GROUP BY 1"
    with duckdb.connect() as db:
        return dict(db.execute(sql, {"files": [str(file) for file in files]}).fetchall())


def column_names(files: list[Path]) -> set[str]:
    sql = "DESCRIBE SELECT * FROM read_parquet($files, union_by_name = true)"
    with duckdb.connect() as db:
        return {row[0] for row in db.execute(sql, {"files": [str(f) for f in files]}).fetchall()}


def mentions(table: str, key: int, files: list[Path]) -> int:
    """How many rows of the files are about this key, whatever happened to it later."""
    column = next(iter(TABLES[table]))
    sql = f"SELECT count(*) FROM read_parquet($files, union_by_name = true) WHERE {column} = $key"
    with duckdb.connect() as db:
        return db.execute(sql, {"files": [str(f) for f in files], "key": key}).fetchone()[0]
