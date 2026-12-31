"""Run SQL on Athena, and see what it cost.

athena = Athena(session, "de_labs_athena", "de-labs-engineers")
answer = athena.run("SELECT count(*) AS clicks FROM clicks WHERE month = ?", "2026-01")
answer.rows, answer.scanned, answer.usd
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import boto3

from labs_common.checks import wait_until

USD_PER_TB = 5.0  # in us-east-1
MB = 1024 * 1024
MINIMUM = 10 * MB  # a query that reads any data is billed for at least this much


class QueryFailed(Exception):
    """Athena gave up on a query, or stopped it. The message says why."""


@dataclass(frozen=True)
class Answer:
    rows: list[dict]
    scanned: int  # bytes read from S3
    reused: bool  # an earlier result was returned, and nothing was read
    seconds: float

    @property
    def usd(self) -> float:
        """The price. Athena rounds up to whole megabytes, and bills 10 of them or more."""
        if not self.scanned:
            return 0.0
        return max(MINIMUM, -(-self.scanned // MB) * MB) / 1024**4 * USD_PER_TB


class Athena:
    def __init__(self, session: boto3.Session, database: str, workgroup: str):
        self.client: Any = session.client("athena")
        self.database, self.workgroup = database, workgroup

    def run(self, sql: str, *parameters: object, reuse_minutes: int = 0) -> Answer:
        """Run one statement and wait for it. Each ? in it takes one parameter."""
        lines = [line for line in sql.splitlines() if not line.lstrip().startswith("--")]
        sql = "\n".join(lines).strip()  # a comment could hide a SELECT, or hold a ? of its own
        request: dict[str, Any] = {
            "QueryString": sql,
            "WorkGroup": self.workgroup,
            "QueryExecutionContext": {"Database": self.database},
        }
        if parameters:
            request["ExecutionParameters"] = [literal(value) for value in parameters]
        if reuse_minutes:
            age = {"Enabled": True, "MaxAgeInMinutes": reuse_minutes}
            request["ResultReuseConfiguration"] = {"ResultReuseByAgeConfiguration": age}
        query_id = self.client.start_query_execution(**request)["QueryExecutionId"]

        def ended() -> dict | None:
            query = self.client.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
            return query if query["Status"]["State"] not in ("QUEUED", "RUNNING") else None

        query = wait_until(ended, "the query", timeout=300, interval=1)
        if query["Status"]["State"] != "SUCCEEDED":
            raise QueryFailed(query["Status"].get("StateChangeReason", query["Status"]["State"]))
        statistics = query["Statistics"]
        return Answer(
            rows=self._rows(query_id) if sql.upper().startswith("SELECT") else [],
            scanned=statistics.get("DataScannedInBytes", 0),
            reused=statistics.get("ResultReuseInformation", {}).get("ReusedPreviousResult", False),
            seconds=statistics.get("TotalExecutionTimeInMillis", 0) / 1000,
        )

    def _rows(self, query_id: str) -> list[dict]:
        rows, columns = [], []
        for page in self.client.get_paginator("get_query_results").paginate(
            QueryExecutionId=query_id
        ):
            result = page["ResultSet"]
            columns = result["ResultSetMetadata"]["ColumnInfo"]
            rows += [[cell.get("VarCharValue") for cell in row["Data"]] for row in result["Rows"]]
        # The first row of a SELECT holds the names of the columns.
        return [
            {
                column["Name"]: value(text, column["Type"])
                for column, text in zip(columns, row, strict=True)
            }
            for row in rows[1:]
        ]


def literal(item: object) -> str:
    """Write a value the way ExecutionParameters wants it: as a piece of SQL."""
    match item:
        case bool():
            return str(item).lower()
        case int() | float():
            return str(item)
        case datetime():  # before date, because a datetime is also a date
            return f"TIMESTAMP '{item:%Y-%m-%d %H:%M:%S}'"
        case date():
            return f"DATE '{item:%Y-%m-%d}'"
        case str():
            return "'" + item.replace("'", "''") + "'"
    raise TypeError(f"no SQL for {type(item).__name__}")


def value(text: str | None, kind: str) -> object:
    """Athena returns everything as text. Convert the common types back."""
    if text is None:
        return None
    if kind in ("tinyint", "smallint", "integer", "bigint"):
        return int(text)
    if kind in ("float", "real", "double"):
        return float(text)
    if kind == "boolean":
        return text == "true"
    return text
