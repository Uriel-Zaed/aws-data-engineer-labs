import pandas as pd
import pytest

from labs_common import store


@pytest.fixture(scope="module")
def small():
    return store.generate(orders=2_000)


def test_same_seed_gives_same_data(small):
    again = store.generate(orders=2_000)
    for name, table in small.tables().items():
        pd.testing.assert_frame_equal(table, again.tables()[name])


def test_different_seed_gives_different_data(small):
    assert not small.orders.equals(store.generate(orders=2_000, seed=1).orders)


def test_foreign_keys_exist(small):
    assert small.orders["customer_id"].isin(small.customers["customer_id"]).all()
    assert small.order_items["order_id"].isin(small.orders["order_id"]).all()
    assert small.order_items["product_id"].isin(small.products["product_id"]).all()
    assert small.clicks["customer_id"].isin(small.customers["customer_id"]).all()


def test_wholesale_customer_dominates(small):
    share = (small.orders["customer_id"] == store.WHOLESALE_CUSTOMER_ID).mean()
    assert share == pytest.approx(store.WHOLESALE_SHARE, abs=0.04)


def test_some_customers_never_order(small):
    assert not small.customers["customer_id"].isin(small.orders["customer_id"]).all()


def test_rejects_a_store_that_is_too_small():
    with pytest.raises(ValueError):
        store.generate(orders=10)
