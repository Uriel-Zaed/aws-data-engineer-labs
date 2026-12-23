"""The AWS Backup operations behind the demo, and the comparison that proves a restore."""

import uuid

import pandas as pd

from labs_common.checks import wait_until

BACKUP_ACTIVE = {"CREATED", "PENDING", "RUNNING", "ABORTING"}
RESTORE_ACTIVE = {"PENDING", "RUNNING"}
# AWS promises no times. Small backups usually take minutes, a DynamoDB restore 5 to 30 or more.
BACKUP_TIMEOUT = 45 * 60
RESTORE_TIMEOUT = 75 * 60


def to_items(orders: pd.DataFrame) -> list[dict]:
    return [
        {"order_id": row.order_id, "status": row.status, "total_cents": row.total_cents}
        for row in orders.itertuples()
    ]


def load(table, items: list[dict]) -> None:
    with table.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)


def read_table(table) -> list[dict]:
    items, request = [], {"ConsistentRead": True}
    while True:
        reply = table.scan(**request)
        items += reply["Items"]
        if "LastEvaluatedKey" not in reply:
            return items
        request["ExclusiveStartKey"] = reply["LastEvaluatedKey"]


def damage(table, items: list[dict], delete: int, change: int) -> None:
    """The accident: some orders disappear and others get a wrong total."""
    with table.batch_writer() as batch:
        for item in items[:delete]:
            batch.delete_item(Key={"order_id": item["order_id"]})
        for item in items[delete : delete + change]:
            batch.put_item(Item=item | {"total_cents": 0})


def differences(original: list[dict], current: list[dict]) -> dict[str, int]:
    """Compare every item in full, not just the number of items."""
    before = {item["order_id"]: item for item in original}
    after = {item["order_id"]: item for item in current}
    return {
        "missing": len(before.keys() - after.keys()),
        "changed": sum(before[key] != after[key] for key in before.keys() & after.keys()),
        "added": len(after.keys() - before.keys()),
    }


def start_backup(backup, vault: str, role_arn: str, resource_arn: str, tags: dict) -> str:
    """An on-demand backup that expires after a day, in case nothing else deletes it."""
    return backup.start_backup_job(
        BackupVaultName=vault,
        ResourceArn=resource_arn,
        IamRoleArn=role_arn,
        IdempotencyToken=str(uuid.uuid4()),
        StartWindowMinutes=60,
        CompleteWindowMinutes=120,
        Lifecycle={"DeleteAfterDays": 1},
        RecoveryPointTags=tags,
    )["BackupJobId"]


def wait_for_backup(backup, job_id: str, what: str) -> str:
    """Wait for a backup job and return the ARN of its recovery point."""

    def done() -> str | None:
        job = backup.describe_backup_job(BackupJobId=job_id)
        if job["State"] == "COMPLETED":
            return job["RecoveryPointArn"]
        if job["State"] not in BACKUP_ACTIVE:
            raise SystemExit(f"FAILED: backup {job['State']}: {job.get('StatusMessage')}")
        return None

    return wait_until(done, f"the backup of {what}", timeout=BACKUP_TIMEOUT, interval=15)


def start_table_restore(backup, recovery_point: str, role_arn: str, new_name: str) -> str:
    # AWS Backup cannot copy tags to a restored table, and fails if asked to.
    return backup.start_restore_job(
        RecoveryPointArn=recovery_point,
        IamRoleArn=role_arn,
        IdempotencyToken=str(uuid.uuid4()),
        ResourceType="DynamoDB",
        Metadata={"targetTableName": new_name, "encryptionType": "Default"},
    )["RestoreJobId"]


def start_volume_restore(backup, recovery_point: str, role_arn: str, zone: str, size: int) -> str:
    """A snapshot belongs to the region, so the new volume can be in any zone."""
    return backup.start_restore_job(
        RecoveryPointArn=recovery_point,
        IamRoleArn=role_arn,
        IdempotencyToken=str(uuid.uuid4()),
        ResourceType="EBS",
        Metadata={
            "availabilityZone": zone,
            "volumeType": "gp3",
            "volumeSize": str(size),
            "encrypted": "true",
        },
        CopySourceTagsToRestoredResource=True,
    )["RestoreJobId"]


def wait_for_restore(backup, job_id: str, what: str) -> str:
    """Wait for a restore job and return the ARN of what it created."""

    def done() -> str | None:
        job = backup.describe_restore_job(RestoreJobId=job_id)
        if job["Status"] == "COMPLETED":
            return job["CreatedResourceArn"]
        if job["Status"] not in RESTORE_ACTIVE:
            raise SystemExit(f"FAILED: restore {job['Status']}: {job.get('StatusMessage')}")
        return None

    return wait_until(done, f"the restore of {what}", timeout=RESTORE_TIMEOUT, interval=15)
