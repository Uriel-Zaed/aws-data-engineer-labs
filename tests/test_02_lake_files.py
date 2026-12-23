import io

import pandas as pd
import pytest
from lake_files import curated_files, raw_files

from labs_common import store


@pytest.fixture(scope="module")
def small():
    return store.generate(orders=2_000)


def test_raw_has_one_file_per_table(small):
    files = raw_files(small)
    assert set(files) == {f"raw/{name}/{name}.parquet" for name in small.tables()}
    assert all(body.endswith(b"PAR1") for body in files.values())


def test_every_order_lands_in_the_folder_of_its_month(small):
    parts = []
    for key, body in curated_files(small.orders).items():
        part = pd.read_parquet(io.BytesIO(body))
        months = part["ordered_at"].dt.strftime("year=%Y/month=%m").unique()
        assert key == f"curated/orders/{months.item()}/orders.parquet"
        parts.append(part)
    together = pd.concat(parts).sort_values("order_id")["order_id"].tolist()
    assert together == small.orders["order_id"].tolist()
