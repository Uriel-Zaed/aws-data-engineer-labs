"""Remove what the demo itself created. Terraform does not know about any of it.

Everything is looked up in AWS instead of remembered, so this also works for the remains of an
earlier run that was killed. The demo runs it at the start and, whatever happens, at the end.
"""

import signal
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import backup_ops as ops

from labs_common.checks import error_code, wait_until

TAGS = {"Project": "aws-data-engineer-labs", "Lab": "08-storage-and-backup"}
RESTORED_TABLE_PREFIX = "de-labs-restored-"


def as_list(tags: dict[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


@dataclass
class Cleaner:
    backup: object
    ec2: object
    dynamodb: object
    vault: str
    servers: list[str]  # managed by Terraform, never touched
    data_volume: str  # the same
    sources: list[str]  # ARNs of the resources that the demo backs up
    restore_jobs: set[str] = field(default_factory=set)  # started by this run

    def run(self) -> list[str]:
        """Run every step, also after one fails. Returns what went wrong."""
        problems = []
        for step in (
            self.finish_restores,  # first: a restore that still runs will create something
            self.finish_backups,
            self.delete_instances,  # before the volumes that are attached to them
            self.delete_volumes,
            self.delete_tables,
            self.empty_vault,
        ):
            try:
                step()
            except (Exception, SystemExit) as error:  # wait_until gives up with SystemExit
                problems.append(f"{step.__name__}: {error}")
        return problems

    def restores(self) -> list[dict]:
        """The restore jobs from our vault or resources, of this run and of earlier ones."""
        jobs = {}
        for page in self.backup.get_paginator("list_restore_jobs").paginate():
            for job in page["RestoreJobs"]:
                from_our_vault = job.get("BackupVaultArn", "").endswith(f":{self.vault}")
                if from_our_vault or job.get("SourceResourceArn") in self.sources:
                    jobs[job["RestoreJobId"]] = job
        for job_id in self.restore_jobs - jobs.keys():  # a new job may not be listed yet
            jobs[job_id] = self.backup.describe_restore_job(RestoreJobId=job_id)
        return list(jobs.values())

    def finish_restores(self) -> None:
        """A restore cannot be cancelled, so wait for it. Its result is deleted further down."""

        def finished() -> bool:
            return all(job["Status"] not in ops.RESTORE_ACTIVE for job in self.restores())

        if not finished():
            print("cleanup: waiting for a restore, which AWS cannot cancel (up to 75 minutes)")
        wait_until(finished, "running restores", timeout=ops.RESTORE_TIMEOUT, interval=15)

    def active_backups(self) -> list[str]:
        pages = self.backup.get_paginator("list_backup_jobs")
        return [
            job["BackupJobId"]
            for page in pages.paginate(ByBackupVaultName=self.vault)
            for job in page["BackupJobs"]
            if job["State"] in ops.BACKUP_ACTIVE
        ]

    def finish_backups(self) -> None:
        """Ask AWS to stop running backups. If it refuses, they are waited for instead."""
        for job_id in self.active_backups():
            code = error_code(lambda job_id=job_id: self.backup.stop_backup_job(BackupJobId=job_id))
            print(f"cleanup: {'waiting for' if code else 'stopping'} backup job {job_id}")
        wait_until(
            lambda: not self.active_backups(),
            "running backups",
            timeout=ops.BACKUP_TIMEOUT,
            interval=15,
        )

    def tagged(self, operation: str, result: str) -> Iterator[dict]:
        filters = [{"Name": f"tag:{key}", "Values": [value]} for key, value in TAGS.items()]
        for page in self.ec2.get_paginator(operation).paginate(Filters=filters):
            yield from page[result]

    def delete_instances(self) -> None:
        ids = [
            instance["InstanceId"]
            for reservation in self.tagged("describe_instances", "Reservations")
            for instance in reservation["Instances"]
            if instance["InstanceId"] not in self.servers
            and instance["State"]["Name"] != "terminated"
        ]
        if ids:
            print(f"cleanup: terminating {', '.join(ids)}")
            self.ec2.terminate_instances(InstanceIds=ids)
            waiter = self.ec2.get_waiter("instance_terminated")
            waiter.wait(InstanceIds=ids, WaiterConfig={"Delay": 10, "MaxAttempts": 60})

    def managed_volumes(self) -> set[str]:
        """The data volume and the servers' root volumes. Nothing else belongs to Terraform."""
        managed = {self.data_volume}
        reply = self.ec2.describe_instances(InstanceIds=self.servers)
        for reservation in reply["Reservations"]:
            for instance in reservation["Instances"]:
                managed |= {
                    disk["Ebs"]["VolumeId"]
                    for disk in instance["BlockDeviceMappings"]
                    if disk["DeviceName"] == instance["RootDeviceName"]
                }
        return managed

    def volume(self, volume_id: str) -> dict | None:
        # A filter returns nothing for a volume that is gone, where VolumeIds would raise an error.
        found = self.ec2.describe_volumes(Filters=[{"Name": "volume-id", "Values": [volume_id]}])
        return next(iter(found["Volumes"]), None)

    def delete_volumes(self) -> None:
        managed = self.managed_volumes()  # if this fails, nothing is deleted
        found = {volume["VolumeId"] for volume in self.tagged("describe_volumes", "Volumes")}
        # Restored volumes are found by their job too, in case their tags are missing.
        found |= {
            job["CreatedResourceArn"].split("/")[-1]
            for job in self.restores()
            if ":volume/" in job.get("CreatedResourceArn", "")
        }
        each(sorted(found - managed), self.delete_volume)

    def delete_volume(self, volume_id: str) -> None:
        if not self.volume(volume_id):
            return
        print(f"cleanup: deleting volume {volume_id}")
        for force in (False, True):
            if detach(self.ec2, volume_id, force):
                break
        code = error_code(lambda: self.ec2.delete_volume(VolumeId=volume_id))
        if code not in (None, "InvalidVolume.NotFound"):
            raise RuntimeError(f"volume {volume_id}: {code}")

    def delete_tables(self) -> None:
        names = [
            name
            for page in self.dynamodb.get_paginator("list_tables").paginate()
            for name in page["TableNames"]
            if name.startswith(RESTORED_TABLE_PREFIX)
        ]
        each(names, self.delete_table)

    def delete_table(self, name: str) -> None:
        print(f"cleanup: deleting table {name}")

        # A restored table has no tags yet. With them, 'make leftovers' lists it if this fails.
        def tag() -> None:
            arn = self.dynamodb.describe_table(TableName=name)["Table"]["TableArn"]
            self.dynamodb.tag_resource(ResourceArn=arn, Tags=as_list(TAGS))

        error_code(tag)

        def gone() -> bool:
            code = error_code(lambda: self.dynamodb.delete_table(TableName=name))
            if code not in (None, "ResourceInUseException", "ResourceNotFoundException"):
                raise RuntimeError(f"table {name}: {code}")
            return code == "ResourceNotFoundException"

        wait_until(gone, f"table {name} to be deleted", timeout=600, interval=5)

    def empty_vault(self) -> None:
        """Delete every backup. A vault that still holds one cannot be deleted."""
        refused = {}

        def empty() -> bool:
            pages = self.backup.get_paginator("list_recovery_points_by_backup_vault")
            points = [
                point
                for page in pages.paginate(BackupVaultName=self.vault)
                for point in page["RecoveryPoints"]
            ]
            for point in points:
                if point["Status"] != "DELETING":
                    arn = point["RecoveryPointArn"]
                    refused[arn] = error_code(
                        lambda arn=arn: self.backup.delete_recovery_point(
                            BackupVaultName=self.vault, RecoveryPointArn=arn
                        )
                    )
            return not points

        try:
            wait_until(empty, "the vault to become empty", timeout=900, interval=10)
        except SystemExit as error:
            raise RuntimeError(f"{error}; last answers: {refused}") from None


def each(names: list[str], action: Callable[[str], None]) -> None:
    """Apply an action to every name, even if one fails, and report the failures together."""
    problems = []
    for name in names:
        try:
            action(name)
        except (Exception, SystemExit) as error:
            problems.append(str(error))
    if problems:
        raise RuntimeError("; ".join(problems))


def detach(ec2, volume_id: str, force: bool = False) -> bool:
    """Detach a volume if it is attached. Returns whether it is free, or gone, within 2 minutes."""

    def volume() -> dict:
        found = ec2.describe_volumes(Filters=[{"Name": "volume-id", "Values": [volume_id]}])
        return found["Volumes"][0] if found["Volumes"] else {"State": "deleted"}

    for link in volume().get("Attachments", []):
        # Fails if it is being detached already, which is fine: the wait below decides.
        error_code(
            lambda link=link: ec2.detach_volume(
                VolumeId=volume_id, InstanceId=link["InstanceId"], Force=force
            )
        )
    try:
        wait_until(
            lambda: volume()["State"] in ("available", "deleted"), "a volume to detach", timeout=120
        )
    except SystemExit:
        return False
    return True


def stop_on_signal(number, frame) -> None:
    raise SystemExit(128 + number)


@contextmanager
def always_clean(cleaner: Cleaner):
    """Clean up before and after the block, also when it fails or is interrupted."""
    signal.signal(signal.SIGTERM, stop_on_signal)  # by default Python would just die
    print("looking for remains of an earlier run")
    if problems := cleaner.run():
        raise SystemExit("FAILED: could not remove an earlier run:\n  " + "\n  ".join(problems))
    try:
        yield
    finally:
        # From here on, a second Ctrl-C must not interrupt the cleanup.
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, signal.SIG_IGN)
        print("--- removing what the demo created")
        problems = cleaner.run()
        for problem in problems:
            print(f"!!! NOT CLEANED UP: {problem}")
        if problems:
            print("!!! This may still cost money. Look with 'make leftovers', and see the README.")
    if problems:
        raise SystemExit("FAILED: the cleanup is not complete")
