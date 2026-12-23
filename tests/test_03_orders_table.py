import logging

import pytest
from orders_table import NAME, quiet_cleanup, run_all
from pyiceberg.catalog import load_catalog

from labs_common import store


@pytest.fixture
def catalog(tmp_path):
    return load_catalog(
        "local", type="sql", uri=f"sqlite:///{tmp_path}/catalog.db", warehouse=f"file://{tmp_path}"
    )


def test_every_iceberg_step_works_on_a_local_catalog(catalog):
    orders = store.generate(orders=2_000).orders
    run_all(catalog, orders)

    result = catalog.load_table(NAME).scan().to_arrow().to_pandas()
    theirs = (orders["customer_id"] == 2).sum()
    # Minus the forgotten customer, plus an upserted and an appended order, minus one deleted order
    assert len(result) == len(orders) - theirs + 1 + 1 - 1
    assert result["order_id"].is_unique
    assert (result["status"] == "returned").sum() == 2


def test_only_the_expected_cleanup_warning_is_hidden(caplog):
    logger = logging.getLogger("pyiceberg.table.update.snapshot")
    with quiet_cleanup():
        logger.warning("Failed to delete uncommitted manifest: %s", "a.avro")
        logger.warning("something else")
    logger.warning("Failed to delete uncommitted manifest: %s", "b.avro")
    assert caplog.messages == [
        "something else",
        "Failed to delete uncommitted manifest: b.avro",
    ]
