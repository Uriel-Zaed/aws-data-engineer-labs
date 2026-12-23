"""Run SQL on Redshift Serverless through the Data API: no driver, connection or open port.

    db = Redshift("my-workgroup", "shop", secret_arn)
    db.run("select count(*) as n from sales").value()
    db.run("select * from sales where id = :id", id=7).rows
    db.run_all(["insert ...", "delete ..."])     # one session, one transaction

run() waits for the result. submit(), wait() and cancel() are the asynchronous parts below it.
"""

import time
from dataclasses import dataclass
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError

from labs_common.checks import wait_until

DONE = ("FINISHED", "FAILED", "ABORTED")
LONG_POLL = 20  # seconds that one describe_statement call may wait on the server


class QueryError(RuntimeError):
    """A statement failed or was cancelled. `status` is FAILED or ABORTED."""

    def __init__(self, message: str, sql: str = "", status: str = "FAILED"):
        text = " ".join(sql.split())
        super().__init__(f"{message.strip()}\n  in: {text[:300]}" if text else message.strip())
        self.status = status


@dataclass(frozen=True)
class Result:
    rows: list[dict]
    query_id: int  # the same number as query_id in the SYS_ views
    row_count: int  # rows returned, or rows changed by INSERT, UPDATE and DELETE

    def value(self):
        """The first column of the first row."""
        return next(iter(self.rows[0].values()))


class Redshift:
    def __init__(
        self,
        workgroup: str,
        database: str,
        secret_arn: str | None = None,
        region: str = "us-east-1",
        timeout: float = 360,
        client=None,
    ):
        """Sign in with a secret, or without one as the database user of the IAM identity."""
        if not workgroup:
            # Without a workgroup the Data API would use the "express" one, which has 64 RPU.
            raise ValueError("a workgroup name is required")
        self.target = {"WorkgroupName": workgroup, "Database": database}
        if secret_arn:
            self.target["SecretArn"] = secret_arn
        self.timeout = timeout
        self.client = client or boto3.client("redshift-data", region_name=region)

    # Asynchronous

    def submit(self, sql: str | list[str], **parameters) -> str:
        """Start a statement, or a list of them as one transaction, and return its id at once.

        VACUUM and statements about external tables cannot run in a transaction, so not in a list.
        """
        request = dict(self.target)
        if parameters:
            request["Parameters"] = [{"name": k, "value": str(v)} for k, v in parameters.items()]
        if isinstance(sql, str):
            return self.client.execute_statement(Sql=sql, **request)["Id"]
        return self.client.batch_execute_statement(Sqls=sql, **request)["Id"]

    def status(self, statement_id: str) -> str:
        """SUBMITTED, PICKED, STARTED, FINISHED, FAILED or ABORTED."""
        return self.client.describe_statement(Id=statement_id)["Status"]

    def cancel(self, statement_id: str) -> None:
        """Stop a statement. Does nothing if it has already ended."""
        try:
            self.client.cancel_statement(Id=statement_id)
        except ClientError as error:
            if error.response["Error"]["Code"] != "ValidationException":
                raise

    def wait(self, statement_id: str) -> dict:
        """Wait for the end and return the description. Raises QueryError unless it succeeded.

        An interrupted or overdue statement is cancelled, because it would keep costing money.
        """
        deadline = time.monotonic() + self.timeout
        try:
            while True:
                left = deadline - time.monotonic()
                info = self.client.describe_statement(
                    Id=statement_id, WaitTimeSeconds=max(1, min(LONG_POLL, int(left)))
                )
                if info["Status"] in DONE:
                    break
                if time.monotonic() >= deadline:
                    raise QueryError(
                        f"cancelled after {self.timeout:.0f}s",
                        info.get("QueryString", ""),
                        "ABORTED",
                    )
        except BaseException:
            self.cancel(statement_id)
            raise
        if info["Status"] != "FINISHED":
            # In a list, point at the statement that failed.
            failed = next((s for s in info.get("SubStatements", []) if s.get("Error")), info)
            message = failed.get("Error") or info.get("Error") or info["Status"]
            raise QueryError(message, failed.get("QueryString", ""), info["Status"])
        return info

    def _result(self, info: dict) -> Result:
        rows = []
        if info.get("HasResultSet"):
            for page in self.client.get_paginator("get_statement_result").paginate(Id=info["Id"]):
                columns = page["ColumnMetadata"]
                rows += [
                    {c["name"]: _value(f, c) for c, f in zip(columns, record, strict=True)}
                    for record in page["Records"]
                ]
        return Result(rows, info.get("RedshiftQueryId", 0), info.get("ResultRows", 0))

    # Wait for the result

    def run(self, sql: str, **parameters) -> Result:
        """Run one statement. `:name` in the SQL is filled in from the keyword arguments."""
        return self._result(self.wait(self.submit(sql, **parameters)))

    def run_all(self, statements: list[str]) -> list[Result]:
        """Run up to 40 statements in one session and one transaction: all of them or none."""
        info = self.wait(self.submit(statements))
        return [self._result(statement) for statement in info["SubStatements"]]

    # Look behind a query

    def explain(self, sql: str) -> str:
        """The plan, without running the query."""
        return "\n".join(str(next(iter(row.values()))) for row in self.run(f"explain {sql}").rows)

    def steps(self, query_id: int) -> list[dict]:
        """What a finished query really did, step by step, from SYS_QUERY_DETAIL.

        Keys: step, table_name, input_rows, output_rows, blocks_read.
        """
        sql = f"""
            select trim(step_name) as step, trim(table_name) as table_name,
                   input_rows, output_rows, blocks_read
            from sys_query_detail
            where query_id = {int(query_id)} and step_id >= 0
            order by child_query_sequence, stream_id, segment_id, step_id"""
        seen: list[list[dict]] = [[]]

        def complete() -> bool:
            # The rows arrive a moment after the query ends. Two equal answers mean that is over.
            seen.append(self.run(sql).rows)
            return bool(seen[-1]) and seen[-1] == seen[-2]

        wait_until(complete, f"the details of query {query_id}", interval=2)
        return seen[-1]

    def charged_rpu_seconds(self) -> int:
        """What this workgroup has been billed so far. The latest minutes can be missing."""
        return self.run(
            "select coalesce(sum(charged_seconds), 0) as seconds from sys_serverless_usage"
        ).value()


def _value(field: dict, column: dict):
    """Turn a Data API field, such as {"longValue": 5}, into a Python value."""
    if field.get("isNull"):
        return None
    value = next(iter(field.values()))
    kind = column.get("typeName", "")
    if kind == "numeric":  # arrives as text
        number = Decimal(value)
        return int(number) if number == number.to_integral_value() else number
    if kind in ("bpchar", "char"):  # padded with spaces
        return value.rstrip()
    return value
