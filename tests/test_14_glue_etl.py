"""Test the checks of project 14 with a local Spark. Skipped where Spark or Java is missing.

To run them: install Java 17 or newer, then .venv/bin/pip install -e ".[spark]"
"""

import importlib.util
from datetime import datetime
from pathlib import Path

import boto3
import deliveries
import pytest
from botocore.stub import Stubber

from labs_common.store import generate

PROJECT = Path(__file__).parent.parent / "projects/14-glue-etl"


@pytest.fixture(scope="module")
def spark():
    pytest.importorskip("pyspark")
    from pyspark.sql import SparkSession

    try:
        session = (
            SparkSession.builder.master("local[2]")
            .config("spark.sql.session.timeZone", "UTC")
            .config("spark.sql.shuffle.partitions", "2")
            .config("spark.ui.enabled", "false")
            .getOrCreate()
        )
    except Exception as error:  # PySpark has no error of its own for a missing Java
        pytest.skip(f"Spark does not start: {error}")
    yield session
    session.stop()


@pytest.fixture
def check(spark, tmp_path):
    """Give rows to the job the way Glue does: everything as text. Times come back as text too,
    because Python would show them in the time zone of this computer."""
    import orders

    def check(body: bytes):
        (tmp_path / "orders.json").write_bytes(body)
        raw = spark.read.option("primitivesAsString", True).json(str(tmp_path / "orders.json"))
        return orders.check(raw).withColumn(
            "ordered_at", orders.F.date_format("ordered_at", "yyyy-MM-dd HH:mm:ss")
        )

    return check


def problems(checked):
    return {row["order_id"]: row["problem"] for row in checked.collect()}


def test_messy_delivery_becomes_the_original_orders(check):
    import orders

    sent = generate(orders=300).orders
    checked = check(deliveries.messy(sent))
    found = [row.asDict() for row in orders.good(checked).orderBy("order_id").collect()]
    assert found == [{**row, "month": row["ordered_at"][:7]} for row in deliveries.records(sent)]
    reasons = sorted(row["problem"] for row in orders.rejected(checked).collect())
    assert reasons == sorted([*(why for _, why in deliveries.WRONG), "duplicate order_id"])


def test_a_wrong_row_does_not_push_out_a_good_one(check):
    row = {"order_id": 1, "customer_id": 1, "ordered_at": "2026-01-02 00:00:00", "total_cents": 5}
    early = {**row, "ordered_at": "2026-01-01 00:00:00", "status": "nonsense"}
    checked = check(deliveries.to_json([early, {**row, "status": "shipped"}]))
    assert {r["status"]: r["problem"] for r in checked.collect()} == {
        "nonsense": "unknown status",
        "shipped": None,
    }


def test_a_missing_column_is_a_problem_of_every_row(check):
    rows = [
        {"order_id": n, "customer_id": 1, "status": "shipped", "total_cents": 5} for n in (1, 2)
    ]
    assert set(problems(check(deliveries.to_json(rows))).values()) == {
        "ordered_at is missing or not a time"
    }


def test_dollars_pass_every_check_of_a_single_row(check):
    """That is why the draft is also judged as a whole."""
    checked = check(deliveries.in_dollars(generate(orders=300).orders))
    assert set(problems(checked).values()) == {None}


def load_demo():
    spec = importlib.util.spec_from_file_location("demo_14", PROJECT / "demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_demo_finds_the_jobs_of_a_workflow_run(monkeypatch):
    """The stubber compares every request and answer with the API definition of AWS."""
    lab = load_demo().Lab.__new__(load_demo().Lab)
    lab.out, lab.seconds = {"workflow": "w"}, 0
    lab.glue = boto3.client(
        "glue", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x"
    )
    ask = {"Name": "w", "RunId": "wr_1"}

    def job(name, state, seconds, **more):
        run = {"JobName": name, "JobRunState": state, "ExecutionTime": seconds, **more}
        return {"Type": "JOB", "Name": name, "JobDetails": {"JobRuns": [run]}}

    nodes = [
        {"Type": "TRIGGER", "Name": "de-labs-start"},
        job("de-labs-clean", "SUCCEEDED", 70),
        job("de-labs-publish", "FAILED", 30, ErrorMessage="a rule failed"),
        {"Type": "JOB", "Name": "de-labs-never-started", "JobDetails": {}},
    ]
    run = {"Status": "COMPLETED", "StartedOn": datetime(2026, 1, 1), "Graph": {"Nodes": nodes}}
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    with Stubber(lab.glue) as stub:
        # The run before this one still counts as running, so the demo has to try again.
        stub.add_client_error("start_workflow_run", "ConcurrentRunsExceededException")
        stub.add_response("start_workflow_run", {"RunId": "wr_1"}, {"Name": "w"})
        stub.add_response("get_workflow_run", {"Run": run}, {**ask, "IncludeGraph": True})
        stub.add_response("get_workflow_run_properties", {"RunProperties": {"rows": "5"}}, ask)
        found = lab.run()
    assert found["states"] == {"clean": "SUCCEEDED", "publish": "FAILED"}
    assert found["notes"] == {"rows": "5"}
    assert lab.seconds == 70 + 60  # every job is billed for at least one minute
