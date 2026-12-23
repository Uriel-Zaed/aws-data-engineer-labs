"""Run SQL on Aurora through the RDS Data API: HTTPS and IAM instead of a database connection.

    db = connect(cluster_arn, secret_arn, "shop", "us-east-1")
    db.wait_until_ready()
    db.insert("customers", [{"customer_id": 1, "country": "US"}])
    rows = db.run("SELECT * FROM customers WHERE country = :country", country="US")
    with db.transaction() as tx:
        tx.run("UPDATE customers SET country = 'DE' WHERE customer_id = :id", id=1)

Limits of the Data API that callers have to respect:
- One statement per call. It is cancelled after 45 seconds.
- A result may be at most 1 MiB, so aggregate or use LIMIT. A request may be at most 4 MiB.
- A transaction is rolled back after 3 minutes without a call, and after 1 hour in any case.
- A plain SET is lost after the call. Use set_config(name, value, true) inside a transaction.
"""

import json
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from labs_common.checks import wait_until

RESUME_TIMEOUT = 120  # a paused cluster needs about 15 seconds, or 30 and more after a day
BATCH_ROWS = 1_000
BATCH_BYTES = 2 * 1024 * 1024  # well below the 4 MiB limit, because the size is an estimate

# Safe to retry only for a harmless statement: the first one may have run after all.
NOT_READY = {
    "DatabaseResumingException",
    "DatabaseUnavailableException",
    "InternalServerErrorException",
    "ServiceUnavailableError",
    "StatementTimeoutException",
}


@dataclass(frozen=True)
class Database:
    """One database. Inside transaction() it is bound to that transaction. Safe for threads."""

    client: Any
    cluster_arn: str
    secret_arn: str
    name: str
    transaction_id: str | None = None

    def run(self, sql: str, /, **params: object) -> list[dict]:
        """Run one statement. Write parameters as :name. Returns the rows as dicts."""
        reply = self._call(
            "execute_statement",
            sql=sql,
            parameters=to_parameters(params),
            includeResultMetadata=True,
        )
        return to_rows(reply)

    def insert(self, table: str, rows: Iterable[dict], casts: dict[str, str] | None = None) -> int:
        """Insert dicts with the same keys, all or nothing. Returns how many.

        The table and column names go into the SQL as they are, so they must be trusted.
        casts names the type of columns that need one, for example {"embedding": "vector"}.
        """
        rows = list(rows)
        if not rows:
            return 0
        if self.transaction_id is None:
            with self.transaction() as tx:
                return tx.insert(table, rows, casts)
        columns = list(rows[0])
        if any(row.keys() != rows[0].keys() for row in rows):
            raise ValueError("all rows must have the same columns")
        types = casts or {}
        values = [f"CAST(:{c} AS {types[c]})" if c in types else f":{c}" for c in columns]
        sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(values)})"
        for batch in _batches([to_parameters(row) for row in rows]):
            self._call("batch_execute_statement", sql=sql, parameterSets=batch)
        return len(rows)

    @contextmanager
    def transaction(self) -> Iterator["Database"]:
        """Commit at the end of the block, or roll back if anything is raised in it.

        A failed statement ends the transaction, so let its error leave the block.
        """
        if self.transaction_id is not None:
            raise RuntimeError("already in a transaction")
        reply = self._call("begin_transaction")
        tx = replace(self, transaction_id=reply["transactionId"])
        ids = {
            "resourceArn": self.cluster_arn,
            "secretArn": self.secret_arn,
            "transactionId": tx.transaction_id,
        }
        try:
            yield tx
        except BaseException:
            # The transaction may be gone already. Keep the original error either way.
            with suppress(ClientError):
                self.client.rollback_transaction(**ids)
            raise
        self.client.commit_transaction(**ids)

    def wait_until_ready(self, timeout: float = 300) -> None:
        """Wait for a new or paused cluster to answer. Other errors are raised at once."""

        def answers() -> bool:
            try:
                self._send("execute_statement", sql="SELECT 1")
            except ClientError as error:
                if error.response["Error"]["Code"] not in NOT_READY:
                    raise
                return False
            return True

        wait_until(answers, "the database to answer", timeout=timeout)

    def _send(self, operation: str, **request: object) -> dict:
        request |= {
            "resourceArn": self.cluster_arn,
            "secretArn": self.secret_arn,
            "database": self.name,
        }
        if self.transaction_id is not None:
            request["transactionId"] = self.transaction_id
        return getattr(self.client, operation)(**request)

    def _call(self, operation: str, **request: object) -> dict:
        """Send a request. If the cluster is paused, nothing has run yet, so it is safe to retry."""

        def attempt() -> tuple[dict] | None:  # a tuple, because an empty reply is falsy
            try:
                return (self._send(operation, **request),)
            except ClientError as error:
                if error.response["Error"]["Code"] != "DatabaseResumingException":
                    raise
                return None

        return wait_until(attempt, "the paused database to resume", timeout=RESUME_TIMEOUT)[0]


def connect(cluster_arn: str, secret_arn: str, database: str, region: str) -> Database:
    """Prepare access to a cluster. Nothing is sent yet."""
    # The SDK must outwait the 45-second limit of the Data API. It must not retry by itself
    # either: after a lost reply, a retry could run an INSERT twice.
    config = Config(read_timeout=70, retries={"total_max_attempts": 1})
    client = boto3.client("rds-data", region_name=region, config=config)
    return Database(client, cluster_arn, secret_arn, database)


def sql_state(action: Callable[[], object]) -> str | None:
    """Run something and return the SQLSTATE it was refused with, or None if it succeeded.

    Errors that do not come from the database, such as a missing permission, are raised.
    """
    try:
        action()
    except ClientError as error:
        found = re.search(r"SQLState: (\w{5})", error.response["Error"]["Message"])
        if not found:
            raise
        return found[1]
    return None


def to_parameters(values: dict[str, object]) -> list[dict]:
    """Convert Python values to Data API parameters."""
    return [{"name": name, **_to_field(value)} for name, value in values.items()]


def _to_field(value: object) -> dict:
    if hasattr(value, "item"):
        value = value.item()  # NumPy scalar
    if value is None or value != value:  # NaN and NaT differ from themselves: missing in pandas
        return {"value": {"isNull": True}}

    def text(content: str, hint: str) -> dict:
        return {"value": {"stringValue": content}, "typeHint": hint}

    match value:
        case bool():  # before int, because True is also an int
            return {"value": {"booleanValue": value}}
        case int():
            return {"value": {"longValue": value}}
        case float():
            return {"value": {"doubleValue": value}}
        case str():
            return {"value": {"stringValue": value}}
        case bytes():
            return {"value": {"blobValue": value}}
        case Decimal():
            return text(str(value), "DECIMAL")
        case datetime():  # before date, because a datetime is also a date
            if value.tzinfo is not None:
                value = value.astimezone(UTC).replace(tzinfo=None)
            # The Data API accepts milliseconds; anything smaller is cut off.
            return text(value.isoformat(sep=" ", timespec="milliseconds"), "TIMESTAMP")
        case date():
            return text(value.isoformat(), "DATE")
        case UUID():
            return text(str(value), "UUID")
        case dict():
            return text(json.dumps(value), "JSON")
    raise TypeError(f"the Data API has no parameter type for {type(value).__name__}")


def _batches(parameter_sets: list[list[dict]]) -> Iterator[list[list[dict]]]:
    """Split by number of rows and by size."""
    batch, size = [], 0
    for parameters in parameter_sets:
        length = len(repr(parameters).encode())
        if batch and (len(batch) == BATCH_ROWS or size + length > BATCH_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(parameters)
        size += length
    if batch:
        yield batch


def to_rows(reply: dict) -> list[dict]:
    """Convert a reply of ExecuteStatement to dicts of Python values."""
    columns = [(c["label"], c["typeName"]) for c in reply.get("columnMetadata", [])]
    if len({label for label, _ in columns}) < len(columns):
        raise ValueError("two result columns have the same name; rename one with AS")
    return [
        {
            label: _from_field(field, kind)
            for (label, kind), field in zip(columns, record, strict=True)
        }
        for record in reply.get("records", [])
    ]


def _from_field(field: dict, kind: str) -> object:
    if field.get("isNull"):
        return None
    ((member, value),) = field.items()
    if member == "arrayValue":
        ((_, value),) = value.items()  # for example {"longValues": [1, 2]}
        return value
    if member != "stringValue":
        return value
    match kind:
        case "numeric":
            return Decimal(value)
        case "timestamp":
            return datetime.fromisoformat(value)
        case "timestamptz":  # always returned in UTC
            moment = datetime.fromisoformat(value)
            return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        case "date":
            return date.fromisoformat(value)
        case "json" | "jsonb":
            return json.loads(value)
    return value
