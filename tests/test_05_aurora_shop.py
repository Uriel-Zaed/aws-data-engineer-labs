import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import aurora_shop as shop
import numpy as np
import pandas as pd
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from product_vectors import DIMENSIONS, embeddings, nearest, to_literal

from labs_common import aurora, checks, store

ARNS = {"resourceArn": "arn:aws:rds:cluster", "secretArn": "arn:aws:secretsmanager:secret"}
PLACE = ARNS | {"database": "shop"}


@pytest.fixture
def db(monkeypatch):
    """A client without a network. Stubber also checks every request against the API model."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setattr(checks.time, "sleep", lambda seconds: None)
    return aurora.connect(*ARNS.values(), "shop", "us-east-1")


@pytest.fixture
def stub(db):
    with Stubber(db.client) as stub:
        yield stub
        stub.assert_no_pending_responses()


def select(sql="SELECT 1", **extra):
    return PLACE | {"sql": sql, "parameters": [], "includeResultMetadata": True} | extra


# --- Data API helper ---


@pytest.mark.parametrize(
    ("value", "field", "hint"),
    [
        (True, {"booleanValue": True}, None),
        (np.int64(7), {"longValue": 7}, None),
        (1.5, {"doubleValue": 1.5}, None),
        ("x", {"stringValue": "x"}, None),
        (b"x", {"blobValue": b"x"}, None),
        (None, {"isNull": True}, None),
        (float("nan"), {"isNull": True}, None),
        (pd.NaT, {"isNull": True}, None),
        (Decimal("1.10"), {"stringValue": "1.10"}, "DECIMAL"),
        (date(2026, 1, 2), {"stringValue": "2026-01-02"}, "DATE"),
        (
            pd.Timestamp("2026-01-02 03:04:05"),
            {"stringValue": "2026-01-02 03:04:05.000"},
            "TIMESTAMP",
        ),
        (
            datetime.fromisoformat("2026-01-02T03:04:05+02:00"),
            {"stringValue": "2026-01-02 01:04:05.000"},
            "TIMESTAMP",
        ),
        (UUID(int=1), {"stringValue": str(UUID(int=1))}, "UUID"),
        ({"a": 1}, {"stringValue": '{"a": 1}'}, "JSON"),
    ],
)
def test_parameters(value, field, hint):
    expected = {"name": "p", "value": field} | ({"typeHint": hint} if hint else {})
    assert aurora.to_parameters({"p": value}) == [expected]


def test_arrays_are_refused_as_parameters():
    with pytest.raises(TypeError, match="list"):
        aurora.to_parameters({"p": [1, 2]})


def reply(*columns):
    """An ExecuteStatement reply with one row, from (label, type, field)."""
    return {
        "columnMetadata": [{"label": label, "typeName": kind} for label, kind, _ in columns],
        "records": [[field for _, _, field in columns]],
    }


def test_rows():
    columns = [
        ("n", "int4", {"longValue": 7}, 7),
        ("total", "numeric", {"stringValue": "1.10"}, Decimal("1.10")),
        ("nothing", "numeric", {"isNull": True}, None),
        (
            "at",
            "timestamp",
            {"stringValue": "2026-01-02 03:04:05.5"},
            datetime(2026, 1, 2, 3, 4, 5, 500_000),
        ),
        (
            "utc",
            "timestamptz",
            {"stringValue": "2026-01-02 03:04:05"},
            datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        ),
        ("day", "date", {"stringValue": "2026-01-02"}, date(2026, 1, 2)),
        ("doc", "jsonb", {"stringValue": '{"a": 1}'}, {"a": 1}),
        ("list", "_int4", {"arrayValue": {"longValues": [1, 2]}}, [1, 2]),
        ("text", "text", {"stringValue": "2026"}, "2026"),
    ]
    assert aurora.to_rows(reply(*(c[:3] for c in columns))) == [{c[0]: c[3] for c in columns}]
    assert aurora.to_rows({"numberOfRecordsUpdated": 1}) == []


def test_columns_with_the_same_name_are_refused():
    with pytest.raises(ValueError, match="same name"):
        aurora.to_rows(reply(("id", "int4", {"longValue": 1}), ("id", "int4", {"longValue": 2})))


def test_a_paused_cluster_is_retried(db, stub):
    for _ in range(2):
        stub.add_client_error("execute_statement", "DatabaseResumingException")
    stub.add_response("execute_statement", reply(("n", "int4", {"longValue": 1})), select())
    assert db.run("SELECT 1") == [{"n": 1}]


@pytest.mark.parametrize("code", ["StatementTimeoutException", "InternalServerErrorException"])
def test_a_statement_that_may_have_run_is_not_retried(db, stub, code):
    stub.add_client_error("execute_statement", code)
    with pytest.raises(ClientError, match=code):
        db.run("INSERT INTO t VALUES (1)")


def test_giving_up_on_a_cluster_that_does_not_resume(db, stub, monkeypatch):
    monkeypatch.setattr(aurora, "RESUME_TIMEOUT", 0)
    stub.add_client_error("execute_statement", "DatabaseResumingException")
    with pytest.raises(SystemExit, match="resume"):
        db.run("SELECT 1")


def test_wait_until_ready(db, stub):
    stub.add_client_error("execute_statement", "DatabaseUnavailableException")
    stub.add_client_error("execute_statement", "DatabaseResumingException")
    stub.add_response("execute_statement", {}, PLACE | {"sql": "SELECT 1"})
    db.wait_until_ready()
    stub.add_client_error("execute_statement", "AccessDeniedException")
    with pytest.raises(ClientError, match="AccessDenied"):
        db.wait_until_ready()


def test_transaction_commits(db, stub):
    tx_id = {"transactionId": "t1"}
    stub.add_response("begin_transaction", tx_id, PLACE)
    stub.add_response("execute_statement", {}, select(**tx_id))
    stub.add_response("commit_transaction", {}, ARNS | tx_id)
    with db.transaction() as tx:
        tx.run("SELECT 1")
        with pytest.raises(RuntimeError), tx.transaction():
            pass


def test_transaction_rolls_back_and_keeps_the_first_error(db, stub):
    stub.add_response("begin_transaction", {"transactionId": "t1"})
    stub.add_client_error("execute_statement", "DatabaseErrorException", "x; SQLState: 23514")
    stub.add_client_error("rollback_transaction", "TransactionNotFoundException")

    def fail():
        with db.transaction() as tx:
            tx.run("SELECT 1")

    assert aurora.sql_state(fail) == "23514"


def test_a_failed_check_also_rolls_back(db, stub):
    stub.add_response("begin_transaction", {"transactionId": "t1"})
    stub.add_response("rollback_transaction", {}, ARNS | {"transactionId": "t1"})
    with pytest.raises(SystemExit), db.transaction():
        checks.expect(False, "something")


def test_sql_state(db, stub):
    assert aurora.sql_state(lambda: None) is None
    stub.add_client_error("execute_statement", "AccessDeniedException", "not allowed")
    with pytest.raises(ClientError, match="not allowed"):
        aurora.sql_state(lambda: db.run("SELECT 1"))


def test_insert_splits_into_batches_in_one_transaction(db, stub, monkeypatch):
    monkeypatch.setattr(aurora, "BATCH_ROWS", 2)
    rows = [{"id": i, "v": "[1]"} for i in range(3)]
    sql = "INSERT INTO t (id, v) VALUES (:id, CAST(:v AS vector))"
    stub.add_response("begin_transaction", {"transactionId": "t1"})
    for part in (rows[:2], rows[2:]):
        sets = [aurora.to_parameters(row) for row in part]
        request = PLACE | {"transactionId": "t1", "sql": sql, "parameterSets": sets}
        stub.add_response("batch_execute_statement", {}, request)
    stub.add_response("commit_transaction", {})
    assert db.insert("t", rows, casts={"v": "vector"}) == 3
    assert db.insert("t", []) == 0


def test_batches_also_split_by_size(monkeypatch):
    sets = [aurora.to_parameters({"v": "x" * 100})] * 4
    monkeypatch.setattr(aurora, "BATCH_BYTES", 2 * len(repr(sets[0])))
    assert [len(batch) for batch in aurora._batches(sets)] == [2, 2]


def test_rows_with_different_columns_are_refused(db, stub):
    stub.add_response("begin_transaction", {"transactionId": "t1"})
    stub.add_response("rollback_transaction", {})
    with pytest.raises(ValueError, match="same columns"):
        db.insert("t", [{"a": 1}, {"b": 1}])


# --- The shop ---


def test_plans():
    before = [{"Plan": {"Node Type": "Seq Scan", "Relation Name": "orders"}}]
    index = {"Node Type": "Bitmap Index Scan", "Index Name": "orders_by_customer"}
    heap = {"Node Type": "Bitmap Heap Scan", "Relation Name": "orders", "Plans": [index]}
    after = [{"Plan": {"Node Type": "Sort", "Plans": [heap]}}]
    assert shop.scanned_tables(shop.plan_steps(before)) == {"orders"}
    assert shop.used_indexes(shop.plan_steps(before)) == set()
    assert shop.scanned_tables(shop.plan_steps(after)) == set()
    assert shop.used_indexes(shop.plan_steps(after)) == {"orders_by_customer"}


@pytest.mark.parametrize("kind", ["json", "text"])
def test_explain_reads_json_and_text(db, stub, kind):
    plan = json.dumps([{"Plan": {"Node Type": "Result"}}])
    answer = reply(("QUERY PLAN", kind, {"stringValue": plan}))
    stub.add_response("execute_statement", answer, select("EXPLAIN (FORMAT JSON) SELECT 1"))
    assert shop.explain(db, "SELECT 1") == [{"Node Type": "Result"}]


def test_lock_mode_is_checked(db):
    with pytest.raises(ValueError, match="DELETE"):
        shop.lock_product(db, 1, "DELETE")


def test_load_sends_exactly_the_columns_of_the_tables(monkeypatch):
    sent = {}

    class Fake:
        def run(self, sql):
            pass

        def insert(self, table, rows, casts=None):
            sent[table] = set(rows[0])
            aurora.to_parameters(rows[0])  # raises if a type is not supported
            return len(rows)

    data = store.generate(orders=100)
    assert shop.load(Fake(), data) == sum(
        len(t) for t in (data.customers, data.products, data.orders, data.order_items)
    )
    for table, columns in sent.items():
        ddl = next(sql for sql in shop.TABLES if f"CREATE TABLE {table} " in sql)
        declared = set(re.findall(r"^ {8}(\w+) ", ddl, flags=re.MULTILINE))
        assert columns == declared - {"stock"}  # stock has a default


# --- Vectors ---


@pytest.fixture(scope="module")
def products():
    return store.generate(orders=10_000).products


def test_vectors_are_deterministic_and_fit_the_column(products):
    vectors = embeddings(products)
    assert vectors.shape == (len(products), DIMENSIONS)
    assert (vectors == embeddings(products)).all()
    assert to_literal(np.array([0.5, -1])) == "[0.5000,-1.0000]"


def test_nearest():
    vectors = np.array([[1, 0], [0.9, 0.1], [0, 1], [1, 0.01]])
    everything = np.ones(4, dtype=bool)
    assert nearest(vectors, vectors[0], 3, everything) == [1, 4, 2]
    assert nearest(vectors, vectors[0], 3, everything & [False, True, True, False]) == [2, 3]


def test_the_data_supports_the_claims_of_the_demo(products):
    """The demo expects a clear winner order, one category, and an empty first page."""
    vectors = embeddings(products)
    query = vectors[0]
    allowed = (products.product_id != 1).to_numpy() & (products.price_cents < 15_000).to_numpy()
    category = products.category.to_numpy()
    best = np.array(nearest(vectors, query, 40, allowed)) - 1
    assert set(category[best[:5]]) == {category[0]}
    distance = 1 - vectors @ query / np.linalg.norm(vectors, axis=1) / np.linalg.norm(query)
    assert np.diff(distance[best[:6]]).min() > 1e-5  # far above the rounding of 4-byte floats
    everything = np.ones(len(products), dtype=bool)
    assert set(category[np.array(nearest(vectors, query, 20, everything)) - 1]) == {category[0]}
    assert min((allowed & (category == c)).sum() for c in store.CATEGORIES) >= 5
