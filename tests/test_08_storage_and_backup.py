import os
import signal
import subprocess

import backup_ops as ops
import boto3
import demo_cleanup
import pytest
import server_shell as shell
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from demo_cleanup import RESTORED_TABLE_PREFIX, TAGS, Cleaner, always_clean, as_list
from moto import mock_aws

from labs_common import checks, store

REGION = "us-east-1"
VAULT = "vault"
VAULT_ARN = f"arn:aws:backup:{REGION}:123456789012:backup-vault:{VAULT}"
KEY = {
    "KeySchema": [{"AttributeName": "order_id", "KeyType": "HASH"}],
    "AttributeDefinitions": [{"AttributeName": "order_id", "AttributeType": "N"}],
    "BillingMode": "PAY_PER_REQUEST",
}


class Clock:
    """Time passes only when the code sleeps, so waiting for an hour takes no time."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(checks, "time", clock)
    return clock


class FakeBackup:
    """AWS Backup as far as the cleanup uses it. Jobs finish when the clock reaches their time."""

    def __init__(self, clock):
        self.clock = clock
        self.restores, self.backups, self.points = {}, {}, {}
        self.can_stop = True
        self.can_delete = True

    def add_restore(self, job_id, ends_at=0, created="", vault_arn=VAULT_ARN, listed=True):
        self.restores[job_id] = (ends_at, created, vault_arn, listed)

    def describe_restore_job(self, RestoreJobId):
        ends_at, created, vault_arn, _ = self.restores[RestoreJobId]
        job = {"RestoreJobId": RestoreJobId, "BackupVaultArn": vault_arn, "Status": "RUNNING"}
        if self.clock.now >= ends_at:
            job |= {"Status": "COMPLETED", "CreatedResourceArn": created}
        return job

    def describe_backup_job(self, BackupJobId):
        done = self.clock.now >= self.backups[BackupJobId]
        return {
            "BackupJobId": BackupJobId,
            "State": "COMPLETED" if done else "RUNNING",
            "RecoveryPointArn": "point",
        }

    def stop_backup_job(self, BackupJobId):
        if not self.can_stop:
            raise client_error("InvalidRequestException")
        self.backups[BackupJobId] = self.clock.now + 30

    def delete_recovery_point(self, BackupVaultName, RecoveryPointArn):
        if not self.can_delete:
            raise client_error("InvalidRequestException")
        self.points[RecoveryPointArn] = self.clock.now + 20  # stays visible as DELETING

    def pages(self, operation):
        if operation == "list_restore_jobs":
            yield {
                "RestoreJobs": [
                    self.describe_restore_job(job) for job, (*_, on) in self.restores.items() if on
                ]
            }
        elif operation == "list_backup_jobs":
            yield {"BackupJobs": [self.describe_backup_job(job) for job in self.backups]}
        else:
            self.points = {
                arn: gone_at
                for arn, gone_at in self.points.items()
                if gone_at is None or gone_at > self.clock.now
            }
            yield {
                "RecoveryPoints": [
                    {"RecoveryPointArn": arn, "Status": "DELETING" if gone_at else "COMPLETED"}
                    for arn, gone_at in self.points.items()
                ]
            }

    def get_paginator(self, operation):
        fake = self

        class Paginator:
            def paginate(self, **_):
                return fake.pages(operation)

        return Paginator()


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "Operation")


@pytest.fixture
def aws(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        yield


@pytest.fixture
def signals():
    """The cleanup changes the signal handlers. Put them back for the other tests."""
    numbers = (signal.SIGINT, signal.SIGTERM)
    before = [signal.getsignal(number) for number in numbers]
    yield
    for number, handler in zip(numbers, before, strict=True):
        signal.signal(number, handler)


def launch(ec2):
    image = ec2.describe_images()["Images"][0]["ImageId"]
    tags = [{"ResourceType": kind, "Tags": as_list(TAGS)} for kind in ("instance", "volume")]
    reply = ec2.run_instances(ImageId=image, MinCount=1, MaxCount=1, TagSpecifications=tags)
    return reply["Instances"][0]["InstanceId"]


def new_volume(ec2, tags=TAGS):
    specs = [{"ResourceType": "volume", "Tags": as_list(tags)}] if tags else []
    zone = f"{REGION}a"
    return ec2.create_volume(AvailabilityZone=zone, Size=1, TagSpecifications=specs)["VolumeId"]


def volumes(ec2):
    return {volume["VolumeId"] for volume in ec2.describe_volumes()["Volumes"]}


@pytest.fixture
def lab(aws, clock):
    """What Terraform deploys: two servers with root volumes, one data volume, one table."""
    ec2 = boto3.client("ec2", region_name=REGION)
    dynamodb = boto3.client("dynamodb", region_name=REGION)
    dynamodb.create_table(TableName="de-labs-backup-orders", **KEY)
    servers = [launch(ec2), launch(ec2)]
    data = new_volume(ec2)
    ec2.attach_volume(VolumeId=data, InstanceId=servers[0], Device="/dev/sdf")
    return Cleaner(
        backup=FakeBackup(clock),
        ec2=ec2,
        dynamodb=dynamodb,
        vault=VAULT,
        servers=servers,
        data_volume=data,
        sources=["table-arn", "volume-arn"],
    )


def state(lab):
    """Everything that exists and matters to the bill."""
    found = lab.ec2.describe_instances()["Reservations"]
    running = {
        i["InstanceId"] for r in found for i in r["Instances"] if i["State"]["Name"] == "running"
    }
    tables = set(lab.dynamodb.list_tables()["TableNames"])
    return running, volumes(lab.ec2), tables, set(lab.backup.points)


def make_remains(lab):
    """Everything the demo can leave behind."""
    launch(lab.ec2)
    new_volume(lab.ec2)
    lab.dynamodb.create_table(TableName=RESTORED_TABLE_PREFIX + "x", **KEY)
    lab.backup.points["point"] = None


def test_cleanup_removes_the_remains_and_nothing_else(lab):
    before = state(lab)
    foreign = new_volume(lab.ec2, tags=None)
    make_remains(lab)
    assert state(lab) != before
    assert lab.run() == []
    running, disks, tables, points = state(lab)
    assert (running, disks - {foreign}, tables, points) == before
    assert foreign in disks
    assert lab.run() == [], "a second cleanup finds nothing and does not fail"


def test_cleanup_detaches_a_restored_volume_from_a_server(lab):
    restored = new_volume(lab.ec2)
    lab.ec2.attach_volume(VolumeId=restored, InstanceId=lab.servers[1], Device="/dev/sdf")
    assert lab.run() == []
    assert restored not in volumes(lab.ec2)
    assert lab.data_volume in volumes(lab.ec2)


def test_a_restored_volume_without_tags_is_found_through_its_job(lab):
    restored = new_volume(lab.ec2, tags=None)
    foreign = new_volume(lab.ec2, tags=None)
    arn = f"arn:aws:ec2:{REGION}:123456789012:volume/"
    lab.backup.add_restore("ours", created=arn + restored)
    lab.backup.add_restore("other", created=arn + foreign, vault_arn="arn:other-vault")
    assert lab.run() == []
    assert restored not in volumes(lab.ec2)
    assert foreign in volumes(lab.ec2)


@pytest.mark.parametrize("listed", [True, False])
def test_a_running_restore_is_waited_for_and_its_result_deleted(lab, clock, listed):
    restored = new_volume(lab.ec2, tags=None)
    arn = f"arn:aws:ec2:{REGION}:123456789012:volume/{restored}"
    lab.backup.add_restore("job", ends_at=1800, created=arn, listed=listed)
    lab.restore_jobs.add("job")
    assert lab.run() == []
    assert clock.now >= 1800
    assert restored not in volumes(lab.ec2)


def test_a_restore_that_never_ends_is_reported_and_the_rest_is_cleaned(lab):
    before = state(lab)
    make_remains(lab)
    lab.backup.add_restore("job", ends_at=float("inf"))
    problems = lab.run()
    assert len(problems) == 1 and problems[0].startswith("finish_restores")
    assert state(lab) == before


@pytest.mark.parametrize(("can_stop", "at_least"), [(True, 30), (False, 600)])
def test_a_running_backup_is_stopped_or_waited_for(lab, clock, can_stop, at_least):
    lab.backup.can_stop = can_stop
    lab.backup.backups["job"] = 600
    assert lab.run() == []
    assert at_least <= clock.now < at_least + 60


def test_a_backup_that_cannot_be_deleted_is_reported(lab):
    lab.backup.points["point"] = None
    lab.backup.can_delete = False
    problems = lab.run()
    assert len(problems) == 1
    assert "empty_vault" in problems[0] and "InvalidRequestException" in problems[0]


def test_nothing_is_deleted_if_the_servers_volumes_are_unknown(lab):
    new_volume(lab.ec2)
    disks = volumes(lab.ec2)
    lab.servers = ["i-0123456789abcdef0"]
    lab.delete_instances = lambda: None
    assert any("delete_volumes" in problem for problem in lab.run())
    assert volumes(lab.ec2) == disks


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt, SystemExit])
def test_remains_are_removed_whatever_ends_the_demo(lab, signals, error):
    before = state(lab)
    make_remains(lab)  # an earlier run
    with pytest.raises(error):
        with always_clean(lab):
            assert state(lab) == before
            make_remains(lab)
            raise error("stop")
    assert state(lab) == before


def test_sigterm_also_cleans_up(lab, signals):
    before = state(lab)
    with pytest.raises(SystemExit) as stopped:
        with always_clean(lab):
            make_remains(lab)
            os.kill(os.getpid(), signal.SIGTERM)
    assert stopped.value.code == 143
    assert state(lab) == before


def test_a_second_ctrl_c_does_not_stop_the_cleanup(lab, signals, monkeypatch):
    before = state(lab)
    empty_vault = lab.empty_vault

    def interrupted():
        os.kill(os.getpid(), signal.SIGINT)
        empty_vault()

    with pytest.raises(KeyboardInterrupt):
        with always_clean(lab):
            make_remains(lab)
            monkeypatch.setattr(lab, "empty_vault", interrupted)
            raise KeyboardInterrupt
    assert state(lab) == before


def test_an_incomplete_cleanup_fails_the_demo(lab, signals, capsys):
    with pytest.raises(SystemExit, match="not complete"):
        with always_clean(lab):
            lab.backup.points["point"] = None
            lab.backup.can_delete = False
    assert "!!! NOT CLEANED UP" in capsys.readouterr().out


def test_the_cleanup_does_not_hide_the_first_error(lab, signals):
    with pytest.raises(RuntimeError, match="the real reason"):
        with always_clean(lab):
            lab.backup.points["point"] = None
            lab.backup.can_delete = False
            raise RuntimeError("the real reason")


def test_a_stuck_detach_is_forced(clock):
    class Ec2:
        forced = []

        def describe_volumes(self, **_):
            state = "available" if True in self.forced else "in-use"
            return {"Volumes": [{"State": state, "Attachments": [{"InstanceId": "i-1"}]}]}

        def detach_volume(self, VolumeId, InstanceId, Force):
            self.forced.append(Force)

    ec2 = Ec2()
    assert not demo_cleanup.detach(ec2, "vol-1")
    assert demo_cleanup.detach(ec2, "vol-1", force=True)


def test_damage_is_measured_and_repaired(aws):
    table = boto3.resource("dynamodb", region_name=REGION).create_table(TableName="t", **KEY)
    items = ops.to_items(store.generate(orders=200).orders)
    ops.load(table, items)
    same = {"missing": 0, "changed": 0, "added": 0}
    assert ops.differences(items, ops.read_table(table)) == same
    ops.damage(table, items, delete=10, change=5)
    table.put_item(Item={"order_id": 9999})
    found = ops.differences(items, ops.read_table(table))
    assert found == {"missing": 10, "changed": 5, "added": 1}


def test_waiting_for_jobs(clock):
    backup = FakeBackup(clock)
    backup.backups["job"] = 300
    assert ops.wait_for_backup(backup, "job", "x") == "point"
    backup.add_restore("job", ends_at=900, created="copy")
    assert ops.wait_for_restore(backup, "job", "x") == "copy"
    backup.describe_restore_job = lambda **_: {"Status": "FAILED", "StatusMessage": "no access"}
    with pytest.raises(SystemExit, match="no access"):
        ops.wait_for_restore(backup, "job", "x")
    backup.describe_backup_job = lambda **_: {"State": "EXPIRED"}
    with pytest.raises(SystemExit, match="EXPIRED"):
        ops.wait_for_backup(backup, "job", "x")


class FakeSsm:
    def __init__(self, *statuses):
        self.statuses = iter(statuses)

    def send_command(self, **request):
        self.request = request
        return {"Command": {"CommandId": "c"}}

    def get_command_invocation(self, **_):
        status = next(self.statuses)
        if status == "missing":
            raise client_error("InvocationDoesNotExist")
        return {"Status": status, "StandardOutputContent": "out\n", "StandardErrorContent": "err"}


def test_a_command_is_waited_for(clock):
    ssm = FakeSsm("missing", "Pending", "InProgress", "Success")
    assert shell.run(ssm, "i-1", "true") == "out"
    assert ssm.request["Parameters"]["commands"][0].startswith("#!/bin/bash\nset -euo pipefail\n")
    assert shell.try_run(FakeSsm("Failed"), "i-1", "false") == (False, "out", "err")
    with pytest.raises(SystemExit, match="err"):
        shell.run(FakeSsm("TimedOut"), "i-1", "sleep 999")


def test_the_scripts_are_valid_bash():
    scripts = [
        shell.prepare_disk("vol-1"),
        shell.write_random_file("/mnt/ebs/x", 1),
        shell.grow_file_system("vol-1", 1),
        shell.checksum_on_other_disk("vol-1", "x"),
        shell.mount_efs("fs-1"),
        shell.mount_efs_without_tls("fs-1", REGION),
    ]
    for script in scripts:
        subprocess.run(["bash", "-n", "-c", script], check=True)
    assert shell.device("vol-0abc").endswith("_vol0abc")


def test_jobs_are_requested_as_aws_expects(aws):
    """The stubber checks every parameter against the AWS definition of the call."""
    backup = boto3.client("backup", region_name=REGION)
    role = "arn:aws:iam::123456789012:role/backup"
    with Stubber(backup) as stub:
        stub.add_response("start_backup_job", {"BackupJobId": "b"})
        stub.add_response("start_restore_job", {"RestoreJobId": "t"})
        stub.add_response("start_restore_job", {"RestoreJobId": "v"})
        assert ops.start_backup(backup, VAULT, role, "table-arn", TAGS) == "b"
        assert ops.start_table_restore(backup, "point", role, "new-table") == "t"
        assert ops.start_volume_restore(backup, "point", role, f"{REGION}b", 1) == "v"
        stub.assert_no_pending_responses()
