"""Control the DMS task, and fetch the files it writes."""

from pathlib import Path

import boto3

from labs_common.checks import wait_until


class Migration:
    def __init__(self, out: dict, region: str, folder: Path):
        self.out, self.folder = out, folder
        self.dms, self.s3, self.logs = (
            boto3.client(name, region_name=region) for name in ("dms", "s3", "logs")
        )

    def test_connection(self, endpoint_arn: str) -> str | None:
        """Let DMS try to reach a database or bucket. Returns what went wrong, or None."""
        instance = self.out["replication_instance_arn"]
        self.dms.test_connection(ReplicationInstanceArn=instance, EndpointArn=endpoint_arn)

        def ended() -> dict | None:
            filters = [{"Name": "endpoint-arn", "Values": [endpoint_arn]}]
            found = self.dms.describe_connections(Filters=filters)["Connections"]
            return found[0] if found and found[0]["Status"] != "testing" else None

        connection = wait_until(ended, "the connection test", timeout=300, interval=5)
        if connection["Status"] == "successful":
            return None
        return connection.get("LastFailureMessage") or connection["Status"]

    def task(self) -> dict:
        """The state of the task. A failed one stops the demo and shows the end of its log."""
        filters = [{"Name": "replication-task-arn", "Values": [self.out["task_arn"]]}]
        task = self.dms.describe_replication_tasks(Filters=filters)["ReplicationTasks"][0]
        if task["Status"] == "failed":
            self.print_log()
            raise SystemExit(f"FAILED: the task failed: {task.get('LastFailureMessage')}")
        return task

    def start(self, how: str) -> None:
        self.dms.start_replication_task(
            ReplicationTaskArn=self.out["task_arn"], StartReplicationTaskType=how
        )

    def stop(self) -> None:
        self.wait_for("running")  # DMS refuses to stop a task that is still starting
        self.dms.stop_replication_task(ReplicationTaskArn=self.out["task_arn"])
        self.wait_for("stopped")

    def wait_for(self, status: str) -> None:
        wait_until(
            lambda: self.task()["Status"] == status, f"the task to be {status}", 600, interval=5
        )

    def statistics(self) -> dict[str, dict]:
        """What DMS counted for each table."""
        reply = self.dms.describe_table_statistics(ReplicationTaskArn=self.out["task_arn"])
        tables = {table["TableName"]: table for table in reply["TableStatistics"]}
        broken = {name: t["TableState"] for name, t in tables.items() if "rror" in t["TableState"]}
        if broken:
            self.print_log()
            raise SystemExit(f"FAILED: DMS could not copy: {broken}")
        return tables

    def files(self, table: str) -> list[Path]:
        """All files of a table so far. Each is downloaded once, because DMS never changes one."""
        local = []
        pages = self.s3.get_paginator("list_objects_v2")
        for page in pages.paginate(Bucket=self.out["bucket"], Prefix=f"public/{table}/"):
            for item in page.get("Contents", []):
                path = self.folder / item["Key"]
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    self.s3.download_file(self.out["bucket"], item["Key"], str(path))
                local.append(path)
        return local

    def folders(self) -> set[str]:
        """The names of the tables that have files."""
        reply = self.s3.list_objects_v2(Bucket=self.out["bucket"], Prefix="public/")
        return {item["Key"].split("/")[1] for item in reply.get("Contents", [])}

    def print_log(self) -> None:
        reply = self.logs.filter_log_events(logGroupName=self.out["log_group"], limit=1000)
        lines = [event["message"].rstrip() for event in reply["events"]]
        for line in [line for line in lines if "]E:" in line or "]W:" in line][-20:]:
            print(f"    {line}")
