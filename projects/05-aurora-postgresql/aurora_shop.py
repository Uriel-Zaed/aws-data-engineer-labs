"""The SQL behind the demo: tables, orders, locks, query plans and vector search."""

import json

from product_vectors import DIMENSIONS, embeddings, to_literal

from labs_common.aurora import Database
from labs_common.store import Store

STOCK = 100  # of every product at the start

TABLES = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    "DROP TABLE IF EXISTS order_items, orders, products, customers",
    """CREATE TABLE customers (
        customer_id integer PRIMARY KEY,
        email text NOT NULL UNIQUE,
        country text NOT NULL
    )""",
    f"""CREATE TABLE products (
        product_id integer PRIMARY KEY,
        sku text NOT NULL UNIQUE,
        category text NOT NULL,
        price_cents integer NOT NULL CHECK (price_cents > 0),
        stock integer NOT NULL DEFAULT {STOCK} CHECK (stock >= 0),
        embedding vector({DIMENSIONS}) NOT NULL
    )""",
    # A foreign key does not create an index on customer_id. The demo adds it later.
    """CREATE TABLE orders (
        order_id integer PRIMARY KEY,
        customer_id integer NOT NULL REFERENCES customers,
        ordered_at timestamp NOT NULL,
        status text NOT NULL,
        total_cents integer NOT NULL
    )""",
    """CREATE TABLE order_items (
        order_item_id integer PRIMARY KEY,
        order_id integer NOT NULL REFERENCES orders,
        product_id integer NOT NULL REFERENCES products,
        quantity integer NOT NULL CHECK (quantity > 0),
        unit_price_cents integer NOT NULL
    )""",
]

ORDERS_OF_CUSTOMER = "SELECT order_id FROM orders WHERE customer_id = :customer"


def load(db: Database, store: Store) -> int:
    """Create the tables from scratch and fill them. Returns the number of rows."""
    for statement in TABLES:
        db.run(statement)
    vectors = [to_literal(vector) for vector in embeddings(store.products)]
    products = store.products.assign(embedding=vectors)
    count = db.insert("customers", store.customers.to_dict("records"))
    count += db.insert("products", products.to_dict("records"), casts={"embedding": "vector"})
    count += db.insert("orders", store.orders.to_dict("records"))
    count += db.insert("order_items", store.order_items.to_dict("records"))
    db.run("ANALYZE")  # the planner chooses by statistics, so they have to be fresh
    return count


# --- Orders ---


def add_order(
    tx: Database, order_id: int, customer_id: int, product_id: int, quantity: int
) -> None:
    """The first half of a sale. The only item of the order gets the same number as the order."""
    tx.run(
        """INSERT INTO orders
        SELECT CAST(:order_id AS integer), CAST(:customer_id AS integer),
            TIMESTAMP '2026-07-01', 'pending', price_cents * CAST(:quantity AS integer)
        FROM products WHERE product_id = :product_id""",
        order_id=order_id,
        customer_id=customer_id,
        product_id=product_id,
        quantity=quantity,
    )
    tx.run(
        """INSERT INTO order_items
        SELECT CAST(:order_id AS integer), CAST(:order_id AS integer),
            product_id, CAST(:quantity AS integer), price_cents
        FROM products WHERE product_id = :product_id""",
        order_id=order_id,
        product_id=product_id,
        quantity=quantity,
    )


def take_stock(tx: Database, product_id: int, quantity: int) -> None:
    """The second half of a sale. Locks the product's row until the transaction ends."""
    tx.run(
        "UPDATE products SET stock = stock - :quantity WHERE product_id = :product_id",
        product_id=product_id,
        quantity=quantity,
    )


def stock_of(db: Database, product_id: int) -> int:
    """A plain read: it takes no row lock and never waits for one."""
    rows = db.run("SELECT stock FROM products WHERE product_id = :id", id=product_id)
    return rows[0]["stock"]


def order_exists(db: Database, order_id: int) -> bool:
    return bool(db.run("SELECT order_id FROM orders WHERE order_id = :id", id=order_id))


# --- Locks ---


def set_local(tx: Database, name: str, value: str) -> None:
    """SET LOCAL, written as a function so that it can take parameters."""
    tx.run("SELECT set_config(:name, :value, true) AS value", name=name, value=value)


def lock_product(tx: Database, product_id: int, mode: str) -> None:
    """Lock a row FOR UPDATE or FOR SHARE. NOWAIT: fail at once if someone else holds it."""
    if mode not in ("UPDATE", "SHARE"):
        raise ValueError(f"unknown lock mode {mode}")
    tx.run(
        f"SELECT product_id FROM products WHERE product_id = :id FOR {mode} NOWAIT",
        id=product_id,
    )


def session_id(tx: Database) -> int:
    return tx.run("SELECT pg_backend_pid() AS pid")[0]["pid"]


def is_blocked_by(db: Database, waiting: int, holding: int) -> bool:
    """Ask PostgreSQL itself whether one session is waiting for a lock of the other."""
    rows = db.run(
        """SELECT CAST(:holding AS integer) = ANY(pg_blocking_pids(CAST(:waiting AS integer)))
        AS blocked""",
        waiting=waiting,
        holding=holding,
    )
    return rows[0]["blocked"]


# --- Query plans ---


def explain(db: Database, sql: str, **params: object) -> list[dict]:
    """The steps of the plan that PostgreSQL would use. The query itself does not run."""
    plan = db.run(f"EXPLAIN (FORMAT JSON) {sql}", **params)[0]["QUERY PLAN"]
    return plan_steps(json.loads(plan) if isinstance(plan, str) else plan)


def plan_steps(plan: list[dict]) -> list[dict]:
    """Flatten the tree of a JSON plan."""
    steps, todo = [], [plan[0]["Plan"]]
    while todo:
        step = todo.pop()
        steps.append(step)
        todo += step.get("Plans", [])
    return steps


def scanned_tables(steps: list[dict]) -> set[str]:
    """Tables that are read from beginning to end."""
    return {step["Relation Name"] for step in steps if step["Node Type"] == "Seq Scan"}


def used_indexes(steps: list[dict]) -> set[str]:
    return {step["Index Name"] for step in steps if "Index Name" in step}


# --- Vector search ---


def similar_sql(category: bool = False) -> str:
    """Nearest products by cosine distance (<=>), combined with ordinary SQL conditions."""
    only_category = "AND category = :category" if category else ""
    return f"""SELECT product_id, category, price_cents FROM products
        WHERE product_id <> :product_id AND price_cents < :max_price AND stock > 0 {only_category}
        ORDER BY embedding <=> CAST(:query AS vector) LIMIT :how_many"""


def similar(tx: Database, use_index: bool, **params: object) -> tuple[list[dict], set[str]]:
    """Search with or without the HNSW index. Returns the products and the indexes used.

    PostgreSQL may prefer to scan a table as small as this one, so the choice is made for it.
    """
    set_local(tx, "enable_seqscan", "off" if use_index else "on")
    set_local(tx, "enable_indexscan", "on" if use_index else "off")
    sql = similar_sql("category" in params)
    return tx.run(sql, **params), used_indexes(explain(tx, sql, **params))
