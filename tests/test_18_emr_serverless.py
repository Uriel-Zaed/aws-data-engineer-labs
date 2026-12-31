"""Test project 18. The Spark job runs locally, and is skipped where Spark or Java is missing."""

import importlib.util
import io
import json
from pathlib import Path

import pytest

PROJECT = Path(__file__).parent.parent / "projects/18-emr-serverless"


def load(path: str):
    spec = importlib.util.spec_from_file_location(f"emr_{Path(path).stem}", PROJECT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = load("demo.py")


def test_the_share_of_the_busiest_partition():
    assert demo.share({"partitions": [50, 30, 20]}) == 0.5


def test_the_price_adds_up_all_resources():
    billed = {"vCPUHour": 1.0, "memoryGBHour": 4.0, "storageGBHour": 0.0}
    assert demo.price(billed) == pytest.approx(0.0606, abs=0.0001)


def result(seconds: float, partitions: list[int], cents: int = 5) -> dict:
    return {"seconds": seconds, "partitions": partitions, "countries": {"DE": [100, cents, 1]}}


def report(**changes) -> dict:
    even = result(10, [10] * 10)
    ways = {"plain": result(30, [40] + [10] * 6), "salted": even, "adaptive": even}
    return {"spark": "4", "orders": 100, **ways, "broadcast": even} | changes


def test_a_good_report_passes():
    demo.check_report(report(), {"DE": [100, 5]})


@pytest.mark.parametrize(
    "bad",
    [
        {"salted": result(10, [10] * 10, cents=6)},  # a wrong total
        {"adaptive": result(10, [40] + [10] * 6)},  # still uneven
        {"broadcast": result(29, [10] * 10)},  # not faster
    ],
)
def test_a_bad_report_does_not_pass(bad):
    with pytest.raises(SystemExit):
        demo.check_report(report(**bad), {"DE": [100, 5]})


class LocalAws:
    """S3 in a folder, and an EMR application that runs the job on this computer."""

    def __init__(self, spark, folder: Path):
        self.spark, self.folder, self.state = spark, folder, "CREATED"

    def put_object(self, Bucket, Key, Body):  # noqa: N803
        path = self.folder / Key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Body)

    def list_objects_v2(self, Bucket, Prefix):  # noqa: N803
        found = sorted(self.folder.glob(f"{Prefix}*"))
        return {"Contents": [{"Key": str(path.relative_to(self.folder))} for path in found]}

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO((self.folder / Key).read_bytes())}

    def get_application(self, applicationId):  # noqa: N803
        return {"application": {"state": self.state}}

    def start_job_run(self, jobDriver, **_):  # noqa: N803
        spark_submit = jobDriver["sparkSubmit"]
        assert spark_submit["entryPointArguments"][0] == "s3://bucket/input"
        skew = load("job/skew.py")
        found = skew.run(self.spark, str(self.folder / "input"), hashes=2)
        for way in skew.WAYS:  # so little work says nothing about the time
            found[way]["seconds"] = found[way]["partitions"][0]
        (self.folder / "output").mkdir()
        (self.folder / "output/part-0.txt").write_text(json.dumps(found))
        self.state = "STOPPED"
        return {"jobRunId": "job"}

    def get_job_run(self, applicationId, jobRunId):  # noqa: N803
        billed = {"vCPUHour": 0.5, "memoryGBHour": 2.0, "storageGBHour": 1.0}
        run = {"jobRunId": "job", "state": "SUCCESS", "billedResourceUtilization": billed}
        return {"jobRun": run}


def test_the_whole_demo_with_a_local_spark(tmp_path, monkeypatch):
    pytest.importorskip("pyspark")
    from pyspark.sql import SparkSession

    try:
        spark = (
            SparkSession.builder.master("local[4]")
            .config("spark.ui.enabled", "false")
            .getOrCreate()
        )
    except Exception as error:  # PySpark has no error of its own for a missing Java
        pytest.skip(f"Spark does not start: {error}")
    aws = LocalAws(spark, tmp_path)
    out = {"bucket": "bucket", "application": "app", "job_role": "role", "script": "skew.py"}
    monkeypatch.setattr(demo.boto3, "client", lambda *_, **__: aws)
    monkeypatch.setattr(demo, "terraform_outputs", {PROJECT: out}.__getitem__)
    monkeypatch.setattr(demo, "ORDERS", 300_000)
    demo.main()
    spark.stop()
