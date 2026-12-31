"""Test the Athena helper of the shared code against a scripted client."""

from datetime import date, datetime

import pytest

from labs_common.athena import MB, Answer, Athena, QueryFailed, literal, value


class Client:
    """Answers every query the same way, and remembers what was asked."""

    def __init__(self, state="SUCCEEDED", reason=None, pages=()):
        self.status = {"State": state} | ({"StateChangeReason": reason} if reason else {})
        self.pages, self.asked = pages, None

    def client(self, _):
        return self

    def start_query_execution(self, **request):
        self.asked = request
        return {"QueryExecutionId": "1"}

    def get_query_execution(self, **_):
        statistics = {"DataScannedInBytes": 5, "TotalExecutionTimeInMillis": 1500}
        return {"QueryExecution": {"Status": self.status, "Statistics": statistics}}

    def get_paginator(self, _):
        return self

    def paginate(self, **_):
        return self.pages


def page(*rows):
    columns = [{"Name": "id", "Type": "bigint"}, {"Name": "name", "Type": "varchar"}]
    cells = [[{} if c is None else {"VarCharValue": c} for c in row] for row in rows]
    return {
        "ResultSet": {
            "ResultSetMetadata": {"ColumnInfo": columns},
            "Rows": [{"Data": row} for row in cells],
        }
    }


def test_rows_of_all_pages_without_the_header():
    client = Client(pages=[page(("id", "name"), ("1", "a")), page(("2", None))])
    answer = Athena(client, "db", "group").run("SELECT id, name FROM t")
    assert answer.rows == [{"id": 1, "name": "a"}, {"id": 2, "name": None}]
    assert (answer.scanned, answer.seconds, answer.reused) == (5, 1.5, False)


def test_a_statement_that_is_no_select_has_no_rows():
    assert Athena(Client(), "db", "group").run("ALTER TABLE t ADD PARTITION (a = 1)").rows == []


def test_comments_are_not_sent():
    client = Client(pages=[page(("id", "name"), ("1", "a"))])
    answer = Athena(client, "db", "group").run("-- why? because\nSELECT id, name\nFROM t\n", 1)
    assert client.asked["QueryString"] == "SELECT id, name\nFROM t"
    assert len(answer.rows) == 1


def test_parameters_and_reuse_are_sent():
    client = Client(pages=[page(("id", "name"))])
    Athena(client, "db", "group").run("SELECT ?", "it's", reuse_minutes=5)
    assert client.asked["ExecutionParameters"] == ["'it''s'"]
    reuse = client.asked["ResultReuseConfiguration"]["ResultReuseByAgeConfiguration"]
    assert reuse == {"Enabled": True, "MaxAgeInMinutes": 5}


def test_a_failed_query_says_why():
    client = Client(state="CANCELLED", reason="limit was exceeded")
    with pytest.raises(QueryFailed, match="limit was exceeded"):
        Athena(client, "db", "group").run("SELECT 1")


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (7, "7"),
        (True, "true"),
        ("a", "'a'"),
        ("' OR 1=1 --", "''' OR 1=1 --'"),
        (date(2026, 1, 2), "DATE '2026-01-02'"),
        (datetime(2026, 1, 2, 3, 4, 5), "TIMESTAMP '2026-01-02 03:04:05'"),
    ],
)
def test_literal(item, expected):
    assert literal(item) == expected


def test_literal_refuses_what_it_does_not_know():
    with pytest.raises(TypeError):
        literal([1])


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [("5", "bigint", 5), ("1.5", "double", 1.5), ("true", "boolean", True), (None, "bigint", None)],
)
def test_value(text, kind, expected):
    assert value(text, kind) == expected


@pytest.mark.parametrize(
    ("scanned", "billed"), [(0, 0), (1, 10), (10 * MB, 10), (10 * MB + 1, 11), (25 * MB, 25)]
)
def test_price_is_rounded_up_to_10_mb_or_whole_megabytes(scanned, billed):
    price = Answer(rows=[], scanned=scanned, reused=False, seconds=0).usd
    assert price == pytest.approx(billed / 1024**2 * 5)
