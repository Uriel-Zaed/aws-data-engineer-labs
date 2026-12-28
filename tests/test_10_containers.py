"""Test the program in the container with an imitation of S3, and the files of the image."""

import io
import json
import re
from pathlib import Path

import boto3
import demo_steps as steps
import job
import pyarrow.parquet as pq
import pytest
import yaml
from moto import mock_aws

from labs_common import order_files as sample

PROJECT = Path(__file__).parent.parent / "projects/10-containers"
BUCKET = "shop"


@pytest.fixture
def s3(monkeypatch):
    """An imitation of S3 with the messy and the broken file in it. The credentials are fake."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("BUCKET", BUCKET)
    for name in ("AWS_PROFILE", "AWS_BATCH_JOB_ATTEMPT", "AWS_BATCH_JOB_ARRAY_INDEX"):
        monkeypatch.delenv(name, raising=False)
    with mock_aws():
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_object(Bucket=BUCKET, Key=sample.MESSY_KEY, Body=sample.messy_file())
        s3.put_object(Bucket=BUCKET, Key=sample.BROKEN_KEY, Body=sample.BROKEN)
        yield s3


def results(s3):
    found = s3.list_objects_v2(Bucket=BUCKET)["Contents"]
    return {item["Key"] for item in found if not item["Key"].startswith("incoming/")}


def test_named_file_is_cleaned(s3, capsys):
    assert job.main([sample.MESSY_KEY]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["file"], summary["good"], summary["bad"]) == (sample.MESSY_KEY, 3, 7)
    assert results(s3) == {
        "curated/orders/late orders+fixes.parquet",
        "rejected/orders/late orders+fixes.csv",
    }
    body = s3.get_object(Bucket=BUCKET, Key="curated/orders/late orders+fixes.parquet")["Body"]
    assert pq.read_table(io.BytesIO(body.read())).num_rows == 3


def test_a_corrected_file_removes_the_old_rejects(s3):
    job.main([sample.MESSY_KEY])
    fixed = f"{sample.HEADER}\n1,2,2026-01-01 00:00:00,shipped,3\n".encode()
    s3.put_object(Bucket=BUCKET, Key=sample.MESSY_KEY, Body=fixed)
    assert job.main([sample.MESSY_KEY]) == 0
    assert results(s3) == {"curated/orders/late orders+fixes.parquet"}


def test_broken_file_has_its_own_exit_code_and_does_not_stop_the_others(s3):
    assert job.main([sample.BROKEN_KEY, sample.MESSY_KEY]) == job.BAD_FILE
    assert "curated/orders/late orders+fixes.parquet" in results(s3)


def test_array_index_picks_one_file(s3, monkeypatch, capsys):
    manifest = json.dumps([sample.BROKEN_KEY, sample.MESSY_KEY]).encode()
    s3.put_object(Bucket=BUCKET, Key="batch/files.json", Body=manifest)
    monkeypatch.setenv("AWS_BATCH_JOB_ARRAY_INDEX", "1")
    assert job.main(["--manifest", "batch/files.json"]) == 0
    assert json.loads(capsys.readouterr().out)["file"] == sample.MESSY_KEY


def test_fails_only_as_often_as_asked(s3, monkeypatch):
    codes = []
    for attempt in ("1", "2"):
        monkeypatch.setenv("AWS_BATCH_JOB_ATTEMPT", attempt)
        codes.append(job.main(["--fail-attempts", "1", sample.MESSY_KEY]))
    assert codes == [1, 0]


def test_files_outside_incoming_are_refused(s3):
    with pytest.raises(ValueError, match="not a CSV file in incoming"):
        job.main(["curated/orders/a.csv"])


def test_no_file_at_all_is_a_mistake(s3):
    with pytest.raises(SystemExit):
        job.main([])


# The files that the image is made of


def test_everything_the_image_needs_is_sent_to_the_build():
    sent = steps.context_files()
    assert all(path.is_file() for path in sent.values())
    copied = re.findall(r"^COPY (.+) \S+$", (PROJECT / "container/Dockerfile").read_text(), re.M)
    assert {name for line in copied for name in line.split()} <= sent.keys()
    assert {"Dockerfile", "buildspec.yml"} <= sent.keys()


def test_image_tag_follows_the_content(monkeypatch, tmp_path):
    tag = steps.image_tag()
    assert re.fullmatch(r"[0-9a-f]{12}", tag) and tag == steps.image_tag()
    changed = tmp_path / "job.py"
    changed.write_text("print('new')")
    files = steps.context_files() | {"job.py": changed}
    monkeypatch.setattr(steps, "context_files", lambda: files)
    assert steps.image_tag() != tag


def test_buildspec_pushes_only_after_a_build():
    phases = yaml.safe_load((PROJECT / "container/buildspec.yml").read_text())["phases"]
    assert list(phases) == ["build"]
    assert [c.split()[1] for c in phases["build"]["commands"][1:]] == ["build", "push"]


def test_batch_gives_up_at_once_on_the_exit_code_of_a_broken_file():
    terraform = (PROJECT / "terraform/batch.tf").read_text()
    assert re.search(rf'on_exit_code\s*=\s*"{job.BAD_FILE}"\s*\n\s*action\s*=\s*"exit"', terraform)
