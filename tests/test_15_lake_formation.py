import importlib.util
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

PROJECT = Path(__file__).parent.parent / "projects/15-lake-formation"
ME = "arn:aws:iam::123456789012:user/me"
OTHER = "arn:aws:iam::123456789012:user/other"
SETTINGS = {
    "DataLakeAdmins": [{"DataLakePrincipalIdentifier": OTHER}],
    "CreateDatabaseDefaultPermissions": [
        {
            "Principal": {"DataLakePrincipalIdentifier": "IAM_ALLOWED_PRINCIPALS"},
            "Permissions": ["ALL"],
        }
    ],
    "CreateTableDefaultPermissions": [],
    "Parameters": {"CROSS_ACCOUNT_VERSION": "4"},
    "TrustedResourceOwners": ["210987654321"],
}


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_15", PROJECT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def client():
    with mock_aws():
        client = boto3.client("lakeformation", region_name="us-east-1")
        client.put_data_lake_settings(DataLakeSettings=SETTINGS)
        yield client


def settings(client) -> dict:
    return client.get_data_lake_settings()["DataLakeSettings"]


def test_adding_an_administrator_changes_nothing_else(client):
    before = settings(client)
    load("admin").change(client, "add", ME)
    after = settings(client)
    assert [a["DataLakePrincipalIdentifier"] for a in after.pop("DataLakeAdmins")] == [OTHER, ME]
    assert after == {name: value for name, value in before.items() if name != "DataLakeAdmins"}


def test_add_and_remove_restore_the_settings(client):
    before = settings(client)
    load("admin").change(client, "add", ME)
    load("admin").change(client, "remove", ME)
    assert settings(client) == before


def test_removing_twice_is_harmless(client):
    before = settings(client)
    load("admin").change(client, "remove", ME)
    assert settings(client) == before


def test_an_existing_administrator_is_refused(client):
    """Otherwise the cleanup would take away rights that this project never gave."""
    before = settings(client)
    with pytest.raises(SystemExit, match="already"):
        load("admin").change(client, "add", OTHER)
    assert settings(client) == before


def test_the_iam_default_can_be_switched_off_and_on(client):
    demo = load("demo")
    boto3.client("glue", region_name="us-east-1").create_database(DatabaseInput={"Name": "d"})
    boto3.client("glue", region_name="us-east-1").create_table(
        DatabaseName="d", TableInput={"Name": "t"}
    )

    def everybody() -> list:
        found = client.list_permissions()["PrincipalResourcePermissions"]
        return [p for p in found if p["Principal"] == demo.EVERYBODY]

    demo.iam_decides(client, "d", "t", on=True)
    assert len(everybody()) == 1
    demo.iam_decides(client, "d", "t", on=False)
    assert everybody() == []


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (
            "COLUMN_NOT_FOUND: Column 'email' cannot be resolved or requester is not authorized",
            True,
        ),
        ("Insufficient permissions to execute the query", True),
        ("SYNTAX_ERROR: mismatched input", False),
        ([{"email": "a@example.com"}], False),
        ([], False),
    ],
)
def test_only_errors_about_access_count_as_refused(answer, expected):
    assert load("demo").refused(answer) is expected
