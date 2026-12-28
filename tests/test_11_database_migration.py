"""Test the rebuilding of tables with files like those DMS writes, and the rules DMS gets."""

import json
from datetime import datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import rebuild

PROJECT = Path(__file__).parent.parent / "projects/11-database-migration"
NOON = datetime(2026, 7, 1, 12)
SCHEMA = pa.schema(
    [
        ("Op", pa.string()),
        ("order_id", pa.int32()),
        ("customer_id", pa.int32()),
        ("ordered_at", pa.timestamp("us")),
        ("status", pa.string()),
        ("total_cents", pa.int32()),
        ("change_seq", pa.string()),
    ]
)


def row(op, order_id, status=None, seq=""):
    """One row of a file. A delete only has the primary key, as PostgreSQL logs nothing more."""
    rest = {} if op == "D" else {"customer_id": 1, "ordered_at": NOON, "total_cents": 5}
    return {"Op": op, "order_id": order_id, "status": status, "change_seq": seq, **rest}


def seq(number):
    return f"20260701120000{number:021d}"


@pytest.fixture
def write(tmp_path):
    def write(name, rows, schema=SCHEMA):
        pq.write_table(pa.Table.from_pylist(rows, schema), tmp_path / name)
        return tmp_path / name

    return write


@pytest.fixture
def load(write):
    return write("LOAD00000001.parquet", [row("I", n, "pending") for n in (1, 2, 3)])


def statuses(files):
    return {found["order_id"]: found["status"] for found in rebuild.rebuild("orders", files)}


def test_full_load_alone_is_the_table(load):
    assert rebuild.rebuild("orders", [load])[0] == {
        "order_id": 1,
        "customer_id": 1,
        "ordered_at": NOON,
        "status": "pending",
        "total_cents": 5,
    }


def test_insert_update_delete(load, write):
    changes = [row("U", 1, "shipped", seq(1)), row("D", 2, seq=seq(2)), row("I", 4, "new", seq(3))]
    assert statuses([load, write("a.parquet", changes)]) == {1: "shipped", 3: "pending", 4: "new"}


def test_the_order_of_files_and_rows_does_not_matter(load, write):
    late = write("a.parquet", [row("U", 1, "third", seq(10)), row("U", 1, "first", seq(2))])
    early = write("b.parquet", [row("U", 1, "second", seq(9))])
    assert statuses([late, early, load])[1] == "third"


def test_deleted_and_inserted_again(load, write):
    changes = write("a.parquet", [row("D", 1, seq=seq(1)), row("I", 1, "returned", seq(2))])
    assert statuses([load, changes])[1] == "returned"


def test_inserted_and_deleted_leaves_nothing(load, write):
    changes = write("a.parquet", [row("I", 9, "new", seq(1)), row("D", 9, seq=seq(2))])
    assert 9 not in statuses([load, changes])


def test_a_change_that_arrives_twice_counts_once(load, write):
    """This happens around the end of the full load: the copy may already hold the change."""
    changes = [row("I", 3, "pending", seq(1)), row("I", 3, "pending", seq(1))]
    assert statuses([load, write("a.parquet", changes)]) == dict.fromkeys((1, 2, 3), "pending")


def test_full_load_files_without_op_are_inserts(write):
    columns = [field for field in SCHEMA if field.name != "Op"]
    rows = [{k: v for k, v in row("I", 1, "pending").items() if k != "Op"}]
    load = write("LOAD00000001.parquet", rows, pa.schema(columns))
    change = write("a.parquet", [row("U", 1, "shipped", seq(1))])
    assert statuses([load, change]) == {1: "shipped"}
    assert rebuild.operations([load, change]) == {"I": 1, "U": 1}


def rules():
    found = json.loads((PROJECT / "terraform/table-mappings.json").read_text())["rules"]
    assert len({rule["rule-id"] for rule in found}) == len(found)
    return found


def test_only_the_expected_tables_are_copied():
    chosen = {
        rule["object-locator"]["table-name"]
        for rule in rules()
        if rule["rule-type"] == "selection" and rule["rule-action"] == "include"
    }
    assert chosen == rebuild.TABLES.keys()


def test_change_seq_is_added_and_the_email_removed():
    actions = {rule["rule-action"]: rule for rule in rules() if rule["rule-type"] != "selection"}
    assert actions["add-column"]["value"] == "change_seq"
    assert actions["add-column"]["expression"] == "$AR_H_CHANGE_SEQ"
    assert actions["remove-column"]["object-locator"]["column-name"] == "email"
