"""Test project 17. The demo runs against a local Flink and a stand-in for Kinesis.

That test is skipped where Flink or Java is missing. To run it: install Python 3.12 and Java 17,
then pip install "apache-flink==2.2.0" "moto[server]", and run projects/17-flink/package.py.
"""

import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import boto3
import pytest

PROJECT = Path(__file__).parent.parent / "projects/17-flink"
PORT = 5117
URL = f"http://127.0.0.1:{PORT}"


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"flink_{name}", PROJECT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo, package = load("demo"), load("package")


def row(kind="count", minute="2026-01-01T10:00:00Z", category="toys", orders=1, cents=100, id=None):
    names = ("kind", "minute", "category", "orders", "cents", "order_id")
    return dict(zip(names, (kind, minute, category, orders, cents, id), strict=True))


def test_a_minute_that_comes_twice_counts_once():
    rows = [row(orders=3), row(orders=3), row(category="books"), row("late", id="a5")]
    assert demo.counts(rows) == {("10:00", "toys"): (3, 100), ("10:00", "books"): (1, 100)}


def test_rows_are_described():
    assert demo.describe(row(orders=3, cents=300)) == "10:00 toys: 3 orders, 300 cents"
    assert demo.describe(row("no time", minute=None, id="m")) == "no time: m"


def test_the_package_has_the_code_and_the_connector(tmp_path, monkeypatch):
    jar = b"the connector"
    monkeypatch.setattr(package, "BUILD", tmp_path / "build")
    monkeypatch.setattr(package, "JAR", tmp_path / "build" / "kinesis.jar")
    monkeypatch.setattr(package, "SHA256", hashlib.sha256(jar).hexdigest())
    monkeypatch.setattr("urllib.request.urlopen", lambda url, timeout: io.BytesIO(jar))
    archive = zipfile.ZipFile(package.package())
    assert sorted(archive.namelist()) == ["lib/kinesis.jar", "main.py"]
    assert archive.read("main.py") == (PROJECT / "app/main.py").read_bytes()


def test_an_unexpected_connector_is_refused():
    with pytest.raises(SystemExit):
        package.verified(b"something else")


# --- with a local Flink


class LocalFlink:
    """Answers like the AWS service, and runs the real application on this computer."""

    LOCAL = (
        f", 'aws.endpoint' = '{URL}', 'aws.credentials.provider' = 'BASIC'"
        ", 'aws.credentials.basic.accesskeyid' = 'x', 'aws.credentials.basic.secretkey' = 'x'"
    )

    def __init__(self, app, arns: dict, folder: Path):
        self.app, self.arns, self.folder = app, arns, folder
        self.status, self.job, self.snapshot = "READY", None, None

    def describe_application(self, ApplicationName):  # noqa: N803
        return {"ApplicationDetail": {"ApplicationStatus": self.status}}

    def start_application(self, ApplicationName, RunConfiguration):  # noqa: N803
        from pyflink.table import EnvironmentSettings, TableEnvironment

        env = TableEnvironment.create(EnvironmentSettings.in_streaming_mode())
        env.get_config().set("parallelism.default", "1")
        env.get_config().set("pipeline.jars", package.JAR.as_uri())
        how = RunConfiguration["ApplicationRestoreConfiguration"]["ApplicationRestoreType"]
        if how == "RESTORE_FROM_LATEST_SNAPSHOT":
            env.get_config().set("execution.state-recovery.path", self.snapshot)
        self.job = self.app.start(env, **self.arns, region="us-east-1", extra=self.LOCAL)
        self.status = "RUNNING"

    def stop_application(self, ApplicationName):  # noqa: N803
        from pyflink.java_gateway import get_gateway

        kinds = get_gateway().jvm.org.apache.flink.core.execution.SavepointFormatType
        client = self.job.get_job_client()._j_job_client  # its Python version is broken in 2.2
        self.snapshot = client.stopWithSavepoint(False, self.folder.as_uri(), kinds.CANONICAL).get()
        self.status = "READY"


def test_the_whole_demo_with_a_local_flink(tmp_path, monkeypatch):
    pytest.importorskip("pyflink")
    server = pytest.importorskip("moto.server")
    if not package.JAR.exists():
        pytest.skip("run projects/17-flink/package.py first")
    # The stand-in does not know CBOR, the binary format that the AWS library prefers
    monkeypatch.setenv("JAVA_TOOL_OPTIONS", "-Daws.cborEnabled=false")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    monkeypatch.syspath_prepend(PROJECT / "app")
    app = importlib.import_module("main")
    # It does not know HTTP/2 either
    http1 = "'sink.http-client.protocol.version' = 'HTTP1_1'{extra}"
    monkeypatch.setattr(app, "RESULTS", app.RESULTS.replace("{extra}", f", {http1}"))

    stand_in = server.ThreadedMotoServer(ip_address="127.0.0.1", port=PORT, verbose=False)
    stand_in.start()
    try:
        kinesis = boto3.client("kinesis", region_name="us-east-1", endpoint_url=URL)
        arns = {}
        for name in ("orders", "results"):
            kinesis.create_stream(StreamName=name, ShardCount=1)
            summary = kinesis.describe_stream_summary(StreamName=name)
            arns[name] = summary["StreamDescriptionSummary"]["StreamARN"]
        flink = LocalFlink(app, arns, tmp_path)
        clients = {"kinesis": kinesis, "kinesisanalyticsv2": flink, "logs": None}
        monkeypatch.setattr(demo.boto3, "client", lambda name, **_: clients[name])
        out = {"application": "a", "log_group": "l", "orders": "orders", "results": "results"}
        monkeypatch.setattr(demo, "terraform_outputs", {PROJECT: out}.__getitem__)
        demo.main()
        assert flink.job.get_job_client().get_job_status().result().name == "RUNNING"
        flink.job.get_job_client().cancel().result()
    finally:
        stand_in.stop()


def test_the_application_reads_its_properties(tmp_path, monkeypatch):
    pytest.importorskip("pyflink")
    monkeypatch.syspath_prepend(PROJECT / "app")
    app = importlib.import_module("main")
    groups = [
        {"PropertyGroupId": "kinesis.analytics.flink.run.options", "PropertyMap": {}},
        {"PropertyGroupId": "streams", "PropertyMap": {"orders": "arn"}},
    ]
    (tmp_path / "p.json").write_text(json.dumps(groups))
    monkeypatch.setattr(app, "PROPERTIES", tmp_path / "p.json")
    assert app.settings() == {"orders": "arn"}
