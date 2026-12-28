"""The shop's side: its tables in Aurora, and customers who keep ordering during the migration."""

import re
from datetime import datetime

from labs_common.aurora import Database
from labs_common.store import generate

ORDERS = 2_000
NEW_ORDER = 1_000_000  # orders made during the migration have higher numbers than this
MARKER = 9_000_000  # rows that show that everything before them has arrived
USER = "dms_reader"

CREATE = [
    """CREATE TABLE customers (
        customer_id integer PRIMARY KEY,
        email varchar(256) NOT NULL,
        country varchar(2) NOT NULL
    )""",
    """CREATE TABLE orders (
        order_id integer PRIMARY KEY,
        customer_id integer NOT NULL,
        ordered_at timestamp NOT NULL,
        status varchar(16) NOT NULL,
        total_cents integer NOT NULL
    )""",
    "CREATE TABLE staff_notes (note_id integer PRIMARY KEY, note varchar(100) NOT NULL)",
]


class Shop:
    def __init__(self, db: Database):
        self.db = db
        self.rounds = 0

    def open(self) -> None:
        """Create the tables with their first rows."""
        store = generate(orders=ORDERS)
        for statement in CREATE:
            self.db.run(statement)
        self.db.insert("customers", store.customers.to_dict("records"))
        self.db.insert("orders", store.orders.to_dict("records"))
        self.db.insert("staff_notes", [{"note_id": 1, "note": "not for the data lake"}])

    def allow_dms(self, password: str, encryption: str) -> None:
        """Create or change the user DMS signs in with. It may read data and the log of changes."""
        if not re.fullmatch(r"[A-Za-z0-9]+", password):
            raise ValueError("the password must be letters and digits, as it goes into the SQL")
        exists = self.db.run("SELECT 1 AS found FROM pg_roles WHERE rolname = :name", name=USER)
        with self.db.transaction() as tx:
            tx.run("SELECT set_config('password_encryption', :how, true) AS how", how=encryption)
            tx.run(f"{'ALTER' if exists else 'CREATE'} ROLE {USER} LOGIN PASSWORD '{password}'")
            tx.run(f"GRANT rds_replication TO {USER}")
            tx.run(f"GRANT SELECT ON customers, orders, staff_notes TO {USER}")

    def slots(self) -> list[dict]:
        """Bookmarks in the log. PostgreSQL keeps all changes that a slot has not read yet."""
        return self.db.run("SELECT active FROM pg_replication_slots WHERE slot_type = 'logical'")

    def trade(self) -> None:
        """One busy moment: new orders, changed orders and deleted orders, in one transaction."""
        self.rounds += 1
        first = (self.rounds * 50) % ORDERS
        with self.db.transaction() as tx:
            tx.insert("orders", [order(NEW_ORDER + self.rounds * 10 + n) for n in range(5)])
            tx.run(
                "UPDATE orders SET status = 'shipped', total_cents = total_cents + 1"
                " WHERE order_id BETWEEN :first AND :last",
                first=first,
                last=first + 9,
            )
            tx.run(
                "DELETE FROM orders WHERE order_id BETWEEN :first AND :last",
                first=first + 10,
                last=first + 12,
            )

    def tricky_changes(self) -> None:
        """Changes that go wrong when they are applied in the wrong order, or not at all."""
        with self.db.transaction() as tx:  # born and gone in one transaction
            tx.insert("orders", [order(NEW_ORDER + 1)])
            tx.run("UPDATE orders SET status = 'shipped' WHERE order_id = :id", id=NEW_ORDER + 1)
            tx.run("DELETE FROM orders WHERE order_id = :id", id=NEW_ORDER + 1)
        with self.db.transaction() as tx:  # gone and born again with the same number
            tx.run("DELETE FROM orders WHERE order_id = 1")
            tx.insert("orders", [order(1, status="returned")])
        with self.db.transaction() as tx:  # changed several times in one transaction
            for total in (100, 300, 200):
                tx.run("UPDATE orders SET total_cents = :total WHERE order_id = 2", total=total)
        self.db.run("UPDATE customers SET country = 'NZ' WHERE customer_id = 1")
        self.db.run("DELETE FROM customers WHERE customer_id = 2")

    def cancelled_transaction(self) -> None:
        """A transaction that is rolled back. Nobody may ever see its order."""
        try:
            with self.db.transaction() as tx:
                tx.insert("orders", [order(NEW_ORDER + 2)])
                raise InterruptedError
        except InterruptedError:
            pass

    def mark(self, number: int) -> None:
        """Write the last row for now to both tables."""
        with self.db.transaction() as tx:
            row = {"customer_id": MARKER + number, "email": "marker@example.com", "country": "US"}
            tx.insert("customers", [row])
            tx.insert("orders", [order(MARKER + number)])

    def rows(self, table: str, columns: list[str]) -> list[dict]:
        """A table as it is now, in pages because the Data API returns at most 1 MiB."""
        key, found = columns[0], []
        while True:
            page = self.db.run(
                f"SELECT {', '.join(columns)} FROM {table}"
                f" WHERE {key} > :after ORDER BY {key} LIMIT 1000",
                after=found[-1][key] if found else 0,
            )
            found += page
            if len(page) < 1000:
                return found


def order(order_id: int, status: str = "pending") -> dict:
    return {
        "order_id": order_id,
        "customer_id": 1,
        "ordered_at": datetime(2026, 7, 1, 12, 30),
        "status": status,
        "total_cents": 1_000,
    }
