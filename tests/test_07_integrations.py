"""Test what needs no AWS: the Lambda function, the data, and the SQL that DuckDB can run."""

import json

import duckdb
import integrations as ig
import mask_email
import pytest

from labs_common import store as store_module

ROLE = "arn:aws:iam::123456789012:role/r"


@pytest.fixture(scope="module")
def store():
    return store_module.generate(orders=2_000)


# The Lambda function


def call(*rows):
    """Call the handler the way Redshift does, and read its answer."""
    event = {
        "request_id": "23FF1F97-F28A-44AA-AB67-266ED976BF40",
        "user": "labadmin",
        "database": "shop",
        "external_function": "public.f_mask_email",
        "query_id": 1,
        "num_records": len(rows),
        "arguments": list(rows),
    }
    return json.loads(mask_email.handler(json.loads(json.dumps(event)), None))


def test_handler_answers_every_row_in_order():
    assert call(["Ann@Shop.Example"], [" b@x.org "], ["ü.z@x.org"]) == {
        "success": True,
        "num_records": 3,
        "results": ["a***@shop.example", "b***@x.org", "ü***@x.org"],
    }


def test_handler_keeps_nulls():
    assert call([None], None, ["a@b"])["results"] == [None, None, "a***@b"]
    assert call()["results"] == []


@pytest.mark.parametrize("bad", ["", " ", "US", "@x.org", "ann@", "secret@b@c"])
def test_handler_reports_a_bad_address_without_showing_it(bad):
    answer = call(["a@b"], [bad], ["a@b"])
    assert answer == {"success": False, "error_msg": "not an email address: row 2 of 3"}


def test_handler_crashes_on_a_wrong_declaration():
    # The demo looks for this text in the log.
    with pytest.raises(ValueError, match="too many values to unpack"):
        call(["a@b", "US"])


# Data and SQL


def test_masked_addresses_are_what_the_function_returns(store):
    table = ig.customers(store)
    answer = call(*[[email] for email in table["email"]])
    assert answer["results"] == list(table["masked"])
    known = table["masked"].dropna()
    assert known.is_unique
    assert list(table.loc[table["masked"].isna(), "customer_id"]) == list(ig.NO_EMAIL)


def test_literals():
    assert ig.literal(None) == ig.literal(float("nan")) == "null"
    assert ig.literal(7.0) == "7"
    assert ig.literal("O'Neil\\") == "'O''Neil\\\\'"


def test_loading_and_joining(store):
    """The same statements as in Redshift, with a plain table in the place of the live one."""
    customers = ig.customers(store)
    with duckdb.connect() as db:
        for statement in ig.CREATE_SALES:
            db.sql(statement)
        loads = [
            *ig.inserts("sales.customers", customers.drop(columns="masked")),
            *ig.inserts("sales.order_items", ig.items(store)),
        ]
        assert max(len(sql.encode()) for sql in loads) < 100_000
        for statement in loads:
            db.sql(statement)
        products = store.products
        db.register("frame", products)
        db.sql("create schema live")
        db.sql("create table live.products as select * from frame")

        assert dict(db.sql(ig.LIVE_JOIN).fetchall()) == ig.cents_by_category(store)
        count, cents = db.sql(ig.ITEM_TOTALS.format(table="sales.order_items")).fetchall()[0]
        assert (count, cents) == (len(store.order_items), sum(ig.cents_by_category(store).values()))
        category = products["category"].iloc[0]
        found = db.sql(ig.one_category(category)).fetchall()
        assert 0 < len(found) == (products["category"] == category).sum() < len(products)
        nulls = db.sql("select customer_id from sales.customers where email is null order by 1")
        assert [i for (i,) in nulls.fetchall()] == list(ig.NO_EMAIL)


def test_rendered_sql():
    drop, create = ig.live_schema("db.example.com", "shop", ROLE, "arn:aws:secretsmanager:s")
    assert drop == "drop schema if exists live"
    assert " ".join(create.split()) == (
        "create external schema live from postgres database 'shop' schema 'public'"
        f" uri 'db.example.com' port 5432 iam_role '{ROLE}'"
        " secret_arn 'arn:aws:secretsmanager:s'"
    )
    sql = ig.lambda_function("f_x", "varchar", "mask", ROLE, "max_batch_rows 10")
    assert " ".join(sql.split()) == (
        "create or replace external function f_x(varchar) returns varchar stable"
        f" lambda 'mask' iam_role '{ROLE}' max_batch_rows 10"
    )
    assert ig.share("abc-1")[-1].endswith("to namespace 'abc-1'")
    assert ig.unshare("abc-1").endswith("from namespace 'abc-1'")
    assert ig.open_share("abc-1").endswith("of namespace 'abc-1'")


@pytest.mark.parametrize("render", [ig.share, ig.unshare, ig.open_share])
def test_unsafe_values_are_refused(render):
    with pytest.raises(ValueError, match="unsafe"):
        render("x'; drop schema sales")


class FakeAurora:
    """Remembers the statements and whether they ran in the transaction."""

    def __init__(self, exists):
        self.exists, self.calls, self.inside = exists, [], False

    def run(self, sql, **params):
        self.calls.append((sql, params, self.inside))
        return [{"found": 1}] if self.exists else []

    def transaction(self):
        return self

    def __enter__(self):
        self.inside = True
        return self

    def __exit__(self, *_):
        self.inside = False


@pytest.mark.parametrize(("exists", "verb"), [(False, "CREATE"), (True, "ALTER")])
def test_reader_is_created_or_changed(exists, verb):
    db = FakeAurora(exists)
    ig.set_reader(db, "abc123", "md5")
    _, setting, role, grant = db.calls
    # SET LOCAL only works if the statement that needs it is in the same transaction.
    assert setting[1:] == ({"how": "md5"}, True)
    assert role == (f"{verb} ROLE redshift_reader LOGIN PASSWORD 'abc123'", {}, True)
    assert grant[0] == "GRANT SELECT ON products TO redshift_reader"


def test_reader_password_cannot_break_out_of_the_sql():
    with pytest.raises(ValueError, match="letters and digits"):
        ig.set_reader(FakeAurora(False), "a' SUPERUSER", "md5")
