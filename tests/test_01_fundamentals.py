import pandas as pd
import pytest
from fundamentals import formats, queries, sampling, skew, validation

from labs_common import store


@pytest.fixture(scope="module")
def small():
    return store.generate(orders=2_000)


def test_every_format_is_measured(small, tmp_path):
    table = formats.compare(small.clicks.head(500), tmp_path)
    assert len(table) == 4
    assert (tmp_path / "clicks.parquet").exists()


def test_old_avro_file_reads_with_new_schema():
    assert formats.evolve_schema() == [{"customer_id": 7, "loyalty_tier": "none"}]


def test_stratified_sample_keeps_every_group():
    df = pd.DataFrame({"g": ["big"] * 90 + ["small"] * 10})
    sample = sampling.stratified_sample(df, "g", 0.1, seed=0)
    assert sample["g"].value_counts().to_dict() == {"big": 9, "small": 1}


def test_systematic_sample_can_be_fooled_by_a_pattern():
    df = pd.DataFrame({"g": ["a", "b"] * 50})
    assert sampling.share_error(df, sampling.systematic_sample(df, 2), "g") == 50


def test_imbalance_of_even_partitions_is_one():
    keys = pd.Series([str(i) for i in range(8)])
    assert skew.partition_sizes(keys, 1).tolist() == [8]
    assert skew.imbalance(skew.partition_sizes(keys, 1)) == 1.0


def test_salting_preserves_totals(small):
    direct = small.orders.groupby("customer_id")["total_cents"].sum()
    assert skew.salted_totals(small.orders, 8).to_dict() == direct.to_dict()


def test_checks_count_exactly_the_injected_problems(small):
    before = small.orders.copy()
    broken = validation.check(validation.corrupt(small)).set_index("dimension")["bad_rows"]
    assert broken.to_dict() == {
        "completeness": 3,
        "uniqueness": 1,
        "validity": 4,
        "integrity": 2,
        "consistency": 5,
    }
    pd.testing.assert_frame_equal(small.orders, before)
    assert validation.check(small)["bad_rows"].sum() == 0


def test_join_row_counts_match_pandas(small):
    results = queries.run_all(small)
    count = results["04_joins"].set_index("join_type")["row_count"]
    us = small.customers.query("country == 'US'")[["customer_id"]]
    good = small.orders.query("status != 'cancelled'")[["order_id", "customer_id"]]
    for how in ["inner", "left", "right", "cross"]:
        on = None if how == "cross" else "customer_id"
        assert count[how] == len(us.merge(good, how=how, on=on)), how
    assert count["full"] == len(us.merge(good, how="outer", on="customer_id"))


def test_pivot_and_case_match_pandas(small):
    results = queries.run_all(small)
    assert (
        results["01_aggregate_with_case"]["cancelled"][0]
        == (small.orders["status"] == "cancelled").sum()
    )
    january = small.orders[small.orders["ordered_at"].dt.month == 1]["order_id"]
    items = small.order_items
    expected = items[items["order_id"].isin(january)]["quantity"].sum()
    assert results["03_pivot"]["jan"].sum() == expected
