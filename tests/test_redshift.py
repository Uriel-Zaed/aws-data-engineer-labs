"""Check the Data API helper against botocore's own description of the service."""

import boto3
import pytest
from botocore.stub import ANY, Stubber

from labs_common import checks
from labs_common.redshift import QueryError, Redshift

TARGET = {"WorkgroupName": "test-group", "Database": "shop", "SecretArn": "test-secret"}


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(checks.time, "sleep", lambda _: None)
    client = boto3.client(
        "redshift-data",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    with Stubber(client) as stub:
        yield stub, Redshift("test-group", "shop", "test-secret", client=client)
        stub.assert_no_pending_responses()


def ends(stub, statement="1", status="FINISHED", **extra):
    reply = {"Id": statement, "Status": status, **extra}
    stub.add_response("describe_statement", reply, {"Id": statement, "WaitTimeSeconds": ANY})


def returns(stub, columns, *records, statement="1", token=None, next_token=None):
    reply = {
        "Records": list(records),
        "ColumnMetadata": [{"name": name, "typeName": kind} for name, kind in columns],
    }
    if next_token:
        reply["NextToken"] = next_token
    request = {"Id": statement} | ({"NextToken": token} if token else {})
    stub.add_response("get_statement_result", reply, request)


def test_run_waits_and_converts_values(api):
    stub, db = api
    request = TARGET | {"Sql": "select :x", "Parameters": [{"name": "x", "value": "7"}]}
    stub.add_response("execute_statement", {"Id": "1"}, request)
    ends(stub, status="STARTED")
    ends(stub, HasResultSet=True, RedshiftQueryId=99, ResultRows=2)
    columns = [("n", "int8"), ("total", "numeric"), ("avg", "numeric"), ("c", "bpchar"), ("z", "x")]
    first = [
        {"longValue": 5},
        {"stringValue": "12"},
        {"stringValue": "1.50"},
        {"stringValue": "ab  "},
        {"isNull": True},
    ]
    returns(stub, columns, first, next_token="more")
    returns(stub, columns, [{"longValue": 6}, *first[1:]], token="more")
    result = db.run("select :x", x=7)
    assert result.rows[0] == {"n": 5, "total": 12, "avg": 1.5, "c": "ab", "z": None}
    assert [row["n"] for row in result.rows] == [5, 6]
    assert (result.query_id, result.row_count, result.value()) == (99, 2, 5)


def test_run_all_is_one_batch(api):
    stub, db = api
    sqls = ["insert into t values (1)", "select n from t"]
    stub.add_response("batch_execute_statement", {"Id": "1"}, TARGET | {"Sqls": sqls})
    parts = [
        {"Id": "1:1", "HasResultSet": False, "ResultRows": 1},
        {"Id": "1:2", "HasResultSet": True, "ResultRows": 1},
    ]
    ends(stub, SubStatements=parts)
    returns(stub, [("n", "int4")], [{"longValue": 1}], statement="1:2")
    insert, select = db.run_all(sqls)
    assert (insert.rows, insert.row_count) == ([], 1)
    assert select.value() == 1


def test_a_failure_names_the_error_and_the_statement(api):
    stub, db = api
    stub.add_response("batch_execute_statement", {"Id": "1"}, TARGET | {"Sqls": ["a", "b"]})
    parts = [
        {"Id": "1:1", "QueryString": "a"},
        {"Id": "1:2", "QueryString": "select\n  b", "Error": "ERROR: no b"},
    ]
    ends(stub, status="FAILED", Error="batch failed", SubStatements=parts)
    # A finished statement cannot be cancelled again, so no cancel call is expected here.
    with pytest.raises(QueryError, match="ERROR: no b\n  in: select b") as caught:
        db.run_all(["a", "b"])
    assert caught.value.status == "FAILED"


def test_an_overdue_statement_is_cancelled(api):
    stub, db = api
    db.timeout = 0
    ends(stub, status="STARTED", QueryString="select 1")
    stub.add_response("cancel_statement", {"Status": True}, {"Id": "1"})
    with pytest.raises(QueryError, match="cancelled after 0s") as caught:
        db.wait("1")
    assert caught.value.status == "ABORTED"


def test_an_interrupted_wait_cancels_the_statement(api, monkeypatch):
    stub, db = api

    def interrupt(**_):
        raise KeyboardInterrupt

    monkeypatch.setattr(db.client, "describe_statement", interrupt)
    stub.add_response("cancel_statement", {"Status": True}, {"Id": "1"})
    with pytest.raises(KeyboardInterrupt):
        db.wait("1")


def test_cancelling_a_finished_statement_is_fine_but_other_errors_are_not(api):
    stub, db = api
    stub.add_client_error("cancel_statement", "ValidationException")
    db.cancel("1")
    stub.add_client_error("cancel_statement", "AccessDeniedException")
    with pytest.raises(Exception, match="AccessDenied"):
        db.cancel("1")


def test_steps_wait_until_the_view_stops_changing(api):
    stub, db = api
    columns = [("step", "text"), ("input_rows", "int8")]
    scan = [{"stringValue": "scan"}, {"longValue": 10}]
    for records in ([], [scan], [scan, scan], [scan, scan]):
        stub.add_response("execute_statement", {"Id": "1"}, TARGET | {"Sql": ANY})
        ends(stub, HasResultSet=True)
        returns(stub, columns, *records)
    assert db.steps(99) == [{"step": "scan", "input_rows": 10}] * 2


def test_a_workgroup_is_required():
    with pytest.raises(ValueError, match="workgroup"):
        Redshift("", "d")
