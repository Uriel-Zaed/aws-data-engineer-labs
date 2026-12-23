"""Run every part of project 01 and check its result: make demo P=01"""

import tempfile
from pathlib import Path

import pandas as pd
from fundamentals import formats, queries, sampling, skew, validation

from labs_common import store as store_module


def show(title: str, table: pd.DataFrame) -> None:
    print(f"\n== {title}\n{table.to_string(index=False)}")


def expect(condition: bool, claim: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {claim}")
    print(f"ok: {claim}")


def main() -> None:
    store = store_module.generate()
    print("rows:", {name: len(table) for name, table in store.tables().items()})

    with tempfile.TemporaryDirectory() as folder:
        table = formats.compare(store.clicks, Path(folder))
    show("File formats", table)
    size = table.set_index("format")["size_mb"]
    expect(size["Parquet (snappy)"] < size["CSV"] < size["JSON Lines"], "Parquet < CSV < JSON size")
    expect(
        formats.evolve_schema() == [{"customer_id": 7, "loyalty_tier": "none"}],
        "a newer Avro schema reads an old file and fills in the default",
    )

    table = sampling.compare(store.customers)
    show("Sampling 10% of customers: error in country shares", table)
    error = table.set_index("method")["avg_error_pct_points"]
    expect(error["stratified"] < error["random"], "stratified is closer to the truth than random")

    table = skew.compare(store.orders)
    show("Skew: 20,000 orders over 8 partitions", table)
    before, after = table["largest_vs_average"]
    expect(after < before, "salting makes the partitions more even")
    direct = store.orders.groupby("customer_id")["total_cents"].sum()
    expect(
        skew.salted_totals(store.orders, 32).to_dict() == direct.to_dict(),
        "salted totals equal the direct totals",
    )

    clean = validation.check(store)
    broken = validation.check(validation.corrupt(store))
    show("Data quality on a deliberately broken copy", broken)
    expect(clean["bad_rows"].sum() == 0, "the original data passes every rule")
    expect((broken["bad_rows"] > 0).all(), "every rule catches its injected problem")

    for name, result in queries.run_all(store).items():
        show(f"SQL {name}", result.head(8))
        expect(len(result) > 0, f"{name} returned rows")

    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
