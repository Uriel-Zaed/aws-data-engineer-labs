"""Test that the settings of project 13 fit its data. The queries themselves need Athena."""

import importlib.util
import re
from pathlib import Path

import pytest

from labs_common.store import generate

PROJECT = Path(__file__).parent.parent / "projects/13-athena"
spec = importlib.util.spec_from_file_location("athena_demo", PROJECT / "demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


@pytest.fixture(scope="module")
def clicks():
    return generate(orders=2_000).clicks


def test_all_months_are_inside_the_projected_range(clicks):
    """Athena finds nothing outside the range, and does not say so."""
    text = (PROJECT / "terraform/catalog.tf").read_text()
    first, last = re.search(r'month\.range"\s*=\s*"([\d-]+),([\d-]+)"', text).groups()
    months = demo.monthly(clicks)
    assert first <= min(months) and max(months) <= last
    assert sum(map(len, months.values())) == len(clicks)


def test_table_definition_has_the_columns_of_the_files(clicks):
    text = (PROJECT / "terraform/catalog.tf").read_text()
    assert re.findall(r'\["(\w+)", "\w+"\]', text) == list(clicks.columns)


def test_top_products(clicks):
    top = demo.top_products(clicks)
    assert len(top) == 10
    assert top == sorted(top, key=lambda row: (-row["views"], row["product_id"]))


@pytest.mark.parametrize("name", [path.stem for path in sorted((PROJECT / "sql").glob("*.sql"))])
def test_queries_have_no_open_placeholders(name):
    text = demo.sql(name, source="s", month="m", bucket="b")
    assert "{" not in text and "}" not in text
