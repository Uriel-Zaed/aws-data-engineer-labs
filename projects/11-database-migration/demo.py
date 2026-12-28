"""Move a shop's database to S3 while its customers keep ordering: make demo P=11"""

import json
import tempfile
import time
from pathlib import Path

import boto3
from migration import Migration
from rebuild import TABLES, column_names, mentions, operations, rebuild
from shop import MARKER, NEW_ORDER, ORDERS, Shop

from labs_common.aurora import connect
from labs_common.checks import expect, terraform_outputs, wait_until

REGION = "us-east-1"


def check_connections(run: Migration, shop: Shop) -> None:
    secrets = boto3.client("secretsmanager", region_name=REGION)
    reply = secrets.get_secret_value(SecretId=run.out["dms_secret_arn"])
    password = json.loads(reply["SecretString"])["password"]
    # The DMS guide does not say if it knows the newer way to store passwords, so try it first.
    for encryption in ("scram-sha-256", "md5"):
        shop.allow_dms(password, encryption)
        problem = run.test_connection(run.out["source_endpoint_arn"])
        if problem is None:
            break
        print(f"    with {encryption}: {problem}")
    expect(problem is None, "DMS signs in to Aurora as its own user, who may only read")
    print(f"    password stored as {encryption}")
    problem = run.test_connection(run.out["target_endpoint_arn"])
    if problem:
        print(f"    {problem}")
    expect(problem is None, "DMS reaches the bucket without internet access")


def wait_for_marker(run: Migration, number: int) -> dict[str, list[Path]]:
    """Wait until the last row written to both tables is in S3. Returns all files."""

    def arrived() -> dict[str, list[Path]] | None:
        run.task()  # stops here if the task has failed
        files = {table: run.files(table) for table in TABLES}
        complete = all(
            found and mentions(table, MARKER + number, found) for table, found in files.items()
        )
        return files if complete else None

    return wait_until(arrived, "the last change to reach S3", timeout=600, interval=5)


def same(shop: Shop, files: dict[str, list[Path]]) -> bool:
    """Compare each rebuilt table with Aurora, row by row and value by value."""
    equal = True
    for table, columns in TABLES.items():
        source, copy = shop.rows(table, list(columns)), rebuild(table, files[table])
        print(f"    {table}: {len(source):,} rows in Aurora, {len(copy):,} rebuilt from S3")
        for ours, theirs in zip(source, copy, strict=False):
            if ours != theirs:
                print(f"    first difference: {ours} and {theirs}")
                break
        equal = equal and source == copy
    return equal


def check_migration(run: Migration, shop: Shop) -> None:
    started = time.monotonic()
    run.start("start-replication")
    print("the task is starting, and customers keep ordering")

    def loaded() -> bool:
        shop.trade()
        run.task()
        tables = run.statistics()
        return tables.keys() >= TABLES.keys() and all(
            tables[name]["TableState"] == "Table completed" for name in TABLES
        )

    wait_until(loaded, "the full copy", timeout=900, interval=3)
    during = shop.rounds
    print(f"    full copy done after {time.monotonic() - started:.0f} seconds")
    shop.trade()
    shop.tricky_changes()
    shop.cancelled_transaction()
    shop.mark(1)
    files = wait_for_marker(run, 1)

    loads = [path for path in files["orders"] if path.name.startswith("LOAD")]
    changes = [path for path in files["orders"] if path not in loads]
    expect(
        bool(loads) and bool(changes) and set(operations(loads)) == {"I"},
        "the full copy and the changes after it are in separate files",
    )
    counted = operations(changes)
    expect(counted.keys() == {"I", "U", "D"}, "inserts, updates and deletes all arrived as rows")
    print(f"    orders copied: {operations(loads)['I']:,}, changes: {counted}")
    expect(
        same(shop, files),
        f"copy plus changes equal Aurora, although it changed {during} times during the copy",
    )
    expect(
        mentions("orders", NEW_ORDER + 1, files["orders"]) == 3
        and mentions("orders", NEW_ORDER + 2, files["orders"]) == 0,
        "every step of a committed transaction is there, and nothing of a cancelled one",
    )
    expect(
        run.folders() == TABLES.keys() and "email" not in column_names(files["customers"]),
        "the excluded table and the email addresses never left the database",
    )


def check_interruption(run: Migration, shop: Shop) -> None:
    run.stop()

    def waiting() -> bool:
        slots = shop.slots()
        return bool(slots) and not any(slot["active"] for slot in slots)

    expect(
        wait_until(waiting, "an unused replication slot"),
        "while DMS is stopped, Aurora keeps its place in the log (a replication slot)",
    )
    for _ in range(3):
        shop.trade()
    shop.mark(2)
    run.start("resume-processing")
    files = wait_for_marker(run, 2)
    expect(same(shop, files), "after resuming, the changes made in between arrived as well")


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    db = connect(out["cluster_arn"], out["admin_secret_arn"], out["database_name"], REGION)
    db.wait_until_ready()
    shop = Shop(db)
    shop.open()
    print(f"the shop is open, with {ORDERS:,} orders")
    with tempfile.TemporaryDirectory() as folder:
        run = Migration(out, REGION, Path(folder))
        check_connections(run, shop)
        check_migration(run, shop)
        check_interruption(run, shop)
        for name, table in run.statistics().items():
            counts = {key: table[key] for key in ("FullLoadRows", "Inserts", "Updates", "Deletes")}
            print(f"    DMS counted for {name}: {counts}")
        run.stop()  # so that destroying does not have to wait for it
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
