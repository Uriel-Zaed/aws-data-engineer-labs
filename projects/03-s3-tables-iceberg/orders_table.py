"""The Iceberg features, one function each.

They work on any Iceberg catalog, so the tests run them on a local one without AWS.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import pandas as pd
import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import CommitFailedException, ValidationException
from pyiceberg.expressions import EqualTo, GreaterThanOrEqual
from pyiceberg.table import Table
from pyiceberg.transforms import IdentityTransform, MonthTransform
from pyiceberg.types import StringType

from labs_common.checks import expect

NAME = "store.orders"
FORGOTTEN_CUSTOMER = 2


def to_arrow(orders: pd.DataFrame) -> pa.Table:
    """Iceberg stores timestamps in microseconds."""
    orders = orders.assign(ordered_at=orders["ordered_at"].astype("datetime64[us]"))
    return pa.Table.from_pandas(orders, preserve_index=False).replace_schema_metadata()


def data_files(table: Table) -> set[str]:
    return set(table.inspect.files()["file_path"].to_pylist())


def create(catalog: Catalog, orders: pa.Table) -> Table:
    catalog.create_namespace("store")
    table = catalog.create_table(NAME, schema=orders.schema)
    with table.update_spec() as spec:
        spec.add_field("ordered_at", MonthTransform(), "ordered_month")
    table.append(orders)
    expect(table.scan().count() == len(orders), f"the table holds all {len(orders):,} orders")
    return table


def hidden_partitioning(table: Table) -> None:
    # The filter names ordered_at, a normal column. Nobody has to know about the monthly partitions.
    june = table.scan(row_filter=GreaterThanOrEqual("ordered_at", "2026-06-01T00:00:00"))
    needed, total = len(list(june.plan_files())), len(data_files(table))
    expect(needed < total, f"a date filter reads {needed} of {total} files")


def delete_customer(table: Table) -> None:
    """Row-level delete, as in a "forget me" request."""
    who = EqualTo("customer_id", FORGOTTEN_CUSTOMER)
    before, theirs = table.scan().count(), table.scan(row_filter=who).count()
    expect(theirs > 0, f"customer {FORGOTTEN_CUSTOMER} has {theirs} orders")
    table.delete(who)
    expect(
        table.scan(row_filter=who).count() == 0 and table.scan().count() == before - theirs,
        "deleting that customer removed those rows and no others",
    )


def upsert(table: Table, order_id: int, new_id: int) -> None:
    """Update one order and insert another in a single commit."""
    row = table.scan(row_filter=EqualTo("order_id", order_id)).to_arrow()
    changed = row.to_pandas().assign(status="returned")
    batch = pd.concat([changed, changed.assign(order_id=new_id)])
    result = table.upsert(
        pa.Table.from_pandas(batch, schema=row.schema, preserve_index=False),
        join_cols=["order_id"],
    )
    expect(
        (result.rows_updated, result.rows_inserted) == (1, 1),
        "one upsert updated an order and inserted a new one",
    )


def time_travel(table: Table, first_snapshot: int, original: pa.Table) -> None:
    old = table.scan(snapshot_id=first_snapshot).to_arrow().sort_by("order_id")
    expect(
        old.to_pylist() == original.sort_by("order_id").to_pylist(),
        "the first snapshot still returns the original orders exactly",
    )


def evolve_schema(table: Table) -> None:
    before = data_files(table)
    with table.update_schema() as schema:
        schema.rename_column("total_cents", "amount_cents")
        schema.add_column("coupon", StringType())
    rows = table.scan().to_arrow()
    expect(
        rows["amount_cents"].null_count == 0 and rows["coupon"].null_count == len(rows),
        "after a rename and a new column, old rows keep their amounts and have no coupon",
    )
    expect(data_files(table) == before, "the schema change rewrote no data files")


def evolve_partitions(table: Table, order_id: int, new_id: int) -> None:
    before = data_files(table)
    with table.update_spec() as spec:
        spec.add_field("status", IdentityTransform(), "status")
    row = table.scan(row_filter=EqualTo("order_id", order_id)).to_arrow()
    new = row.set_column(0, row.schema.field(0), pa.array([new_id], row.schema.field(0).type))
    table.append(new)
    files = table.inspect.files()
    expect(
        before < data_files(table) and len(set(files["spec_id"].to_pylist())) == 2,
        "a new partition layout applies to new files, and the old files stay as they are",
    )


@contextmanager
def quiet_cleanup() -> Iterator[None]:
    """Hide one expected warning.

    A refused writer tries to delete the files it no longer needs. S3 Tables does not allow direct
    deletes, because AWS removes unused files itself, so PyIceberg logs a long but harmless error.
    """

    def keep(record: logging.LogRecord) -> bool:
        return not record.getMessage().startswith("Failed to delete uncommitted manifest")

    logger = logging.getLogger("pyiceberg.table.update.snapshot")
    logger.addFilter(keep)
    try:
        yield
    finally:
        logger.removeFilter(keep)


def conflicting_writers(catalog: Catalog, first_order: int, second_order: int) -> None:
    """Two writers start from the same version of the table and delete from the same month."""
    one, two = catalog.load_table(NAME), catalog.load_table(NAME)
    before = one.scan().count()
    one.delete(EqualTo("order_id", first_order))
    try:
        with quiet_cleanup():
            two.delete(EqualTo("order_id", second_order))
        refused = False
    except (CommitFailedException, ValidationException):
        refused = True
    after = catalog.load_table(NAME)
    expect(
        refused and after.scan().count() == before - 1,
        "of two conflicting writers, the second is refused and the table stays correct",
    )


def forget_history(table: Table, first_snapshot: int) -> None:
    """A delete is not enough for privacy: old snapshots still show the rows."""
    who = EqualTo("customer_id", FORGOTTEN_CUSTOMER)
    expect(
        table.scan(row_filter=who, snapshot_id=first_snapshot).count() > 0,
        "time travel still shows the deleted customer",
    )
    current = table.current_snapshot().snapshot_id
    old = [s.snapshot_id for s in table.snapshots() if s.snapshot_id != current]
    table.maintenance.expire_snapshots().by_ids(old).commit()
    table.refresh()
    expect(
        [s.snapshot_id for s in table.snapshots()] == [current],
        "after expiring the old snapshots, that history can no longer be queried",
    )


def run_all(catalog: Catalog, orders: pd.DataFrame) -> Table:
    original = to_arrow(orders)
    table = create(catalog, original)
    first_snapshot = table.current_snapshot().snapshot_id
    new_id = int(orders["order_id"].max()) + 1
    # Orders that the steps may change: from the first month, and not the forgotten customer's.
    usable = orders[orders["customer_id"] != FORGOTTEN_CUSTOMER]["order_id"].head(4).tolist()

    hidden_partitioning(table)
    delete_customer(table)
    upsert(table, usable[0], new_id)
    time_travel(table, first_snapshot, original)
    evolve_schema(table)
    evolve_partitions(table, usable[1], new_id + 1)
    conflicting_writers(catalog, usable[2], usable[3])
    table = catalog.load_table(NAME)
    forget_history(table, first_snapshot)
    return table
