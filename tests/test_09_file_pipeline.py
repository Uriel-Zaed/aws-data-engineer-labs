"""Test the cleaning, and the function with a local imitation of S3 and DynamoDB."""

import csv
import importlib
import io
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

import bench
import boto3
import pyarrow.parquet as pq
import pytest
import yaml
from clean_orders import COLUMNS, SCHEMA, BadFile, clean, to_csv, to_parquet
from moto import mock_aws

from labs_common import order_files as sample
from labs_common import store

PROJECT = Path(__file__).parent.parent / "projects/09-lambda-file-pipeline"
BUCKET = "shop"


# Cleaning


def test_messy_file_gives_the_expected_rows_and_reasons():
    result = clean(sample.messy_file())
    good = [wanted for _, wanted in sample.MESSY if isinstance(wanted, tuple)]
    bad = [wanted for _, wanted in sample.MESSY if isinstance(wanted, str)]
    assert [(r["status"], str(r["ordered_at"]), r["total_cents"]) for r in result.rows] == good
    assert [r.reason for r in result.rejected] == bad
    # Every line went one way or the other, and the line numbers point at the right ones.
    lines = sample.messy_file().decode().splitlines()
    assert len(result.rows) + len(result.rejected) == len(lines) - 1
    assert [lines[r.line - 1] for r in result.rejected] == [
        line for line, wanted in sample.MESSY if isinstance(wanted, str)
    ]


def test_store_orders_survive_the_round_trip():
    orders = store.generate(orders=500).orders
    files = sample.split(orders, 7)
    assert len(files) == 7
    results = [clean(body) for body in files.values()]
    assert not any(r.rejected for r in results)
    rows = [
        row for r in results for row in pq.read_table(io.BytesIO(to_parquet(r.rows))).to_pylist()
    ]
    assert rows == orders[COLUMNS].to_dict("records")


def test_header_may_be_in_any_order_and_start_with_a_byte_order_mark():
    header = "\ufeffStatus,order_id, total_cents,customer_id,ordered_at"
    body = f"{header}\r\npending,1,5,2,2026-01-01 00:00\r\n"
    (row,) = clean(body.encode()).rows
    assert row == {
        "order_id": 1,
        "customer_id": 2,
        "ordered_at": datetime(2026, 1, 1),
        "status": "pending",
        "total_cents": 5,
    }


@pytest.mark.parametrize("value", ["", "1.5", "1_000", "+5", "-1", "٣", "9" * 19, "NaN"])
def test_strange_numbers_are_rejected(value):
    result = clean(f"{sample.HEADER}\n1,2,2026-01-01 00:00:00,shipped,{value}\n".encode())
    assert [r.reason for r in result.rejected] == ["total_cents is not a whole number"]


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"\n",
        b"order_id,status\n1,shipped\n",
        sample.HEADER.encode() + b",order_id\n",
        sample.BROKEN,
        b"PAR1\xff\xfe\x00",
    ],
)
def test_unusable_files_raise(body):
    with pytest.raises(BadFile):
        clean(body)


def test_file_without_rows_gives_an_empty_table_with_the_right_columns():
    assert (
        pq.read_table(io.BytesIO(to_parquet(clean(sample.HEADER.encode()).rows))).schema == SCHEMA
    )


def test_rejected_rows_can_be_read_back():
    raw = f'{sample.HEADER}\n1,2,2026-01-01 00:00:00,"a ""quoted"", status",3\n'
    (row,) = csv.DictReader(io.StringIO(to_csv(clean(raw.encode()).rejected).decode()))
    assert (row["line"], row["reason"]) == ("2", "unknown status")
    assert next(csv.reader([row["raw"]]))[3] == 'a "quoted", status'


# The function


@pytest.fixture
def pipeline(monkeypatch):
    """The function's module, connected to an imitation of AWS. The credentials are fake."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("DONE_TABLE", "done")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET)
        boto3.client("dynamodb").create_table(
            TableName="done",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "file", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "file", "AttributeType": "S"}],
        )
        import pipeline as module

        yield importlib.reload(module)  # it creates its clients when it is imported


def event(key):
    s3 = {"bucket": {"name": BUCKET}, "object": {"key": quote_plus(key, safe="/")}}
    return {"Records": [{"s3": s3}]}


def put(module, key, body):
    module.s3.put_object(Bucket=BUCKET, Key=key, Body=body)


def names(module):
    return {item["Key"] for item in module.s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])}


def test_a_file_becomes_parquet_and_rejects(pipeline):
    put(pipeline, sample.MESSY_KEY, sample.messy_file())
    (answer,) = pipeline.handler(event(sample.MESSY_KEY), None)
    assert answer == {"file": sample.MESSY_KEY, "good": 3, "bad": 7, "skipped": False}
    assert names(pipeline) == {
        sample.MESSY_KEY,
        "curated/orders/late orders+fixes.parquet",
        "rejected/orders/late orders+fixes.csv",
    }


def test_the_same_event_twice_does_the_work_once(pipeline, monkeypatch):
    put(pipeline, sample.MESSY_KEY, sample.messy_file())
    pipeline.handler(event(sample.MESSY_KEY), None)
    monkeypatch.setattr(pipeline, "clean", lambda body: pytest.fail("worked twice"))
    assert pipeline.handler(event(sample.MESSY_KEY), None)[0]["skipped"]


def test_a_corrected_file_replaces_the_old_results(pipeline):
    key = "incoming/orders/a.csv"
    fixed = f"{sample.HEADER}\n1,2,2026-01-01 00:00:00,shipped,3\n".encode()
    # Also back to the first version again, which an "everything ever seen" list would skip.
    for body, bad in [(sample.messy_file(), 7), (fixed, 0), (sample.messy_file(), 7)]:
        put(pipeline, key, body)
        (answer,) = pipeline.handler(event(key), None)
        assert (answer["skipped"], answer["bad"]) == (False, bad)
        assert ("rejected/orders/a.csv" in names(pipeline)) == (bad > 0)


def test_a_run_that_dies_halfway_is_not_remembered(pipeline, monkeypatch):
    put(pipeline, sample.MESSY_KEY, sample.messy_file())
    with monkeypatch.context() as broken:
        broken.setattr(pipeline, "to_csv", lambda rows: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            pipeline.handler(event(sample.MESSY_KEY), None)
    assert not pipeline.handler(event(sample.MESSY_KEY), None)[0]["skipped"]


def test_a_broken_file_fails_and_leaves_nothing(pipeline):
    put(pipeline, sample.BROKEN_KEY, sample.BROKEN)
    with pytest.raises(BadFile):
        pipeline.handler(event(sample.BROKEN_KEY), None)
    assert names(pipeline) == {sample.BROKEN_KEY}


@pytest.mark.parametrize("key", ["curated/orders/a.csv", "incoming/a.parquet", "a.csv"])
def test_other_files_are_refused(pipeline, key):
    with pytest.raises(ValueError, match="not a CSV file in incoming"):
        pipeline.outputs(key)


def test_bench_gives_the_same_answer_every_time():
    first, second = (bench.handler({"rounds": 1000}, None) for _ in range(2))
    assert first["digest"] == second["digest"] and second["warm"]


# The two ways to describe the same function


def test_sam_and_terraform_describe_the_same_function():
    template = yaml.safe_load((PROJECT / "sam/template.yaml").read_text())
    function = template["Resources"]["Pipeline"]["Properties"]
    terraform = (PROJECT / "terraform/functions.tf").read_text()
    block = terraform.split('resource "aws_lambda_function" "pipeline" {')[1].split("\n}\n")[0]

    def setting(name):
        return re.search(rf"^  {name}\s*=\s*\"?([^\"#\n]+?)\"?\s*(?:#.*)?$", block, re.M)[1]

    assert function["Handler"] == setting("handler")
    assert function["Runtime"] == setting("runtime")
    assert str(function["MemorySize"]) == setting("memory_size")
    assert str(function["Timeout"]) == setting("timeout")
    assert function["Layers"][0] in terraform
