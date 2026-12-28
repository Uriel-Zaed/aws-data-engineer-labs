"""Turn a CSV file of orders into clean rows and rejected rows. Knows nothing about AWS.

A bad row is set aside with a reason, and the rest of the file goes on. A file that cannot be
understood at all raises BadFile, because guessing would be worse than stopping.
"""

import csv
import io
import re
from dataclasses import dataclass
from datetime import UTC, datetime

import pyarrow as pa
import pyarrow.parquet as pq

COLUMNS = ["order_id", "customer_id", "ordered_at", "status", "total_cents"]
STATUSES = {"delivered", "shipped", "pending", "cancelled"}
SCHEMA = pa.schema(
    [
        ("order_id", pa.int64()),
        ("customer_id", pa.int64()),
        ("ordered_at", pa.timestamp("ms")),
        ("status", pa.string()),
        ("total_cents", pa.int64()),
    ]
)


class BadFile(Exception):
    """The file as a whole is unusable."""


@dataclass(frozen=True)
class Rejected:
    line: int
    reason: str
    raw: list[str]


@dataclass(frozen=True)
class Result:
    rows: list[dict]
    rejected: list[Rejected]


def clean(body: bytes) -> Result:
    """Check every row. Rows keep their order, and of two rows with one order_id the first wins."""
    try:
        text = body.decode("utf-8-sig")  # Excel likes to put a byte order mark at the start
    except UnicodeDecodeError as error:
        raise BadFile(f"not UTF-8 text: {error.reason} at byte {error.start}") from None

    reader = csv.reader(io.StringIO(text, newline=""))
    rows, rejected, seen = [], [], set()
    try:
        header = [name.strip().lower() for name in next(reader, [])]
        if sorted(header) != sorted(COLUMNS):
            raise BadFile(f"expected the columns {COLUMNS}, found {header}")
        for values in reader:
            if not values:
                continue  # an empty line
            try:
                row = _row(header, values)
                if row["order_id"] in seen:
                    raise ValueError("duplicate order_id")
            except ValueError as error:
                rejected.append(Rejected(reader.line_num, str(error), values))
            else:
                seen.add(row["order_id"])
                rows.append(row)
    except csv.Error as error:
        raise BadFile(f"not a CSV file: {error} in line {reader.line_num}") from None
    return Result(rows, rejected)


def _row(header: list[str], values: list[str]) -> dict:
    if len(values) != len(header):
        raise ValueError(f"expected {len(header)} fields, found {len(values)}")
    raw = {name: value.strip() for name, value in zip(header, values, strict=True)}
    status = raw["status"].lower()
    if status not in STATUSES:
        raise ValueError("unknown status")
    return {
        "order_id": _whole(raw, "order_id"),
        "customer_id": _whole(raw, "customer_id"),
        "ordered_at": _time(raw["ordered_at"]),
        "status": status,
        "total_cents": _whole(raw, "total_cents"),
    }


def _whole(raw: dict[str, str], name: str) -> int:
    # int() alone would also accept "1_000" and "+5". 18 digits always fit in 64 bits.
    if not re.fullmatch(r"[0-9]{1,18}", raw[name]):
        raise ValueError(f"{name} is not a whole number")
    return int(raw[name])


def _time(text: str) -> datetime:
    """A date with a time. With a time zone it is converted to UTC, without one it is UTC."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        moment = None
    if moment is None or len(text) <= len("2026-01-01"):
        raise ValueError("ordered_at is not a date and time")
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def to_parquet(rows: list[dict]) -> bytes:
    sink = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), sink)
    return sink.getvalue()


def to_csv(rejected: list[Rejected]) -> bytes:
    """One line for each rejected row: where it was, why, and the row as it arrived."""
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["line", "reason", "raw"])
    for row in rejected:
        raw = io.StringIO(newline="")
        csv.writer(raw, lineterminator="").writerow(row.raw)
        writer.writerow([row.line, row.reason, raw.getvalue()])
    return out.getvalue().encode()
