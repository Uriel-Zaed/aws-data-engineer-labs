"""Run the .sql files with DuckDB, an in-process analytical database."""

from pathlib import Path

import duckdb
import pandas as pd

from labs_common.store import Store

SQL_DIR = Path(__file__).parent.parent / "sql"


def run_all(store: Store) -> dict[str, pd.DataFrame]:
    with duckdb.connect() as db:
        for name, table in store.tables().items():
            db.register(name, table)
        return {p.stem: db.sql(p.read_text()).df() for p in sorted(SQL_DIR.glob("*.sql"))}
