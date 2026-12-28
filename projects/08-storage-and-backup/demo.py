"""Compare EBS with EFS, then back up, damage and restore: make demo P=08"""

import uuid
from pathlib import Path

import backup_ops as ops
import boto3
import server_shell as shell
from demo_cleanup import RESTORED_TABLE_PREFIX, TAGS, Cleaner, always_clean, as_list, detach

from labs_common import store as store_module
from labs_common.checks import error_code, expect, terraform_outputs, wait_until

REGION = "us-east-1"
GIB = 1024**3
FILE_MB = 20


def zone_of(ec2, instance_id: str) -> str:
    reply = ec2.describe_instances(InstanceIds=[instance_id])
    return reply["Reservations"][0]["Instances"][0]["Placement"]["AvailabilityZone"]


def volume_state(ec2, volume_id: str) -> str:
    found = ec2.describe_volumes(Filters=[{"Name": "volume-id", "Values": [volume_id]}])["Volumes"]
    return found[0]["State"] if found else "deleted"


def attach(ec2, volume_id: str, instance_id: str, device: str) -> str | None:
    """Try to attach a volume. Returns the error code, or None once it is attached."""
    code = error_code(
        lambda: ec2.attach_volume(VolumeId=volume_id, InstanceId=instance_id, Device=device)
    )

    def attached() -> bool:
        volume = ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"][0]
        return [a["State"] for a in volume["Attachments"]] == ["attached"]

    if code is None:
        wait_until(attached, "the volume to be attached")
    return code


def check_plan(out: dict) -> None:
    """The schedule is not waited for, so this checks what it would do."""
    backup = boto3.client("backup", region_name=REGION)
    plan = backup.get_backup_plan(BackupPlanId=out["backup_plan_id"])["BackupPlan"]
    rule = plan["Rules"][0]
    expect(
        rule["ScheduleExpression"] == "cron(0 5 * * ? *)"
        and rule["Lifecycle"]["DeleteAfterDays"] == 7,
        "the backup plan is configured: daily at 05:00 UTC, kept for 7 days (not waited for)",
    )
    selection = backup.get_backup_selection(
        BackupPlanId=out["backup_plan_id"], SelectionId=out["backup_selection_id"]
    )["BackupSelection"]
    tag = selection["ListOfTags"][0]
    tagging = boto3.client("resourcegroupstaggingapi", region_name=REGION)

    def tagged(key: str, value: str) -> set[str]:
        filters = [{"Key": key, "Values": [value]}]
        pages = tagging.get_paginator("get_resources").paginate(TagFilters=filters)
        return {item["ResourceARN"] for page in pages for item in page["ResourceTagMappingList"]}

    # New tags take a moment to be searchable. Once the file system is found by another tag,
    # its absence from the backup selection means something.
    everything = {out["table_arn"], out["volume_arn"], out["file_system_arn"]}
    wait_until(
        lambda: everything <= tagged("Lab", TAGS["Lab"]), "the tags to be searchable", timeout=300
    )
    selected = tagged(tag["ConditionKey"], tag["ConditionValue"])
    expect(
        everything & selected == {out["table_arn"], out["volume_arn"]},
        "its tag matches the table and the EBS volume, but not the EFS file system",
    )


def check_efs(ssm, ec2, out: dict, run_id: str) -> None:
    a, b, file_system = out["server_a"], out["server_b"], out["file_system_id"]
    zones = zone_of(ec2, a), zone_of(ec2, b)
    expect(zones[0] != zones[1], f"the servers are in different zones: {zones[0]} and {zones[1]}")
    for server in (a, b):
        shell.run(ssm, server, shell.mount_efs(file_system), timeout=900)
    path = f"{shell.EFS_PATH}/{run_id}.txt"
    shell.run(ssm, a, f"echo 'from a' > {path}")
    seen = shell.run(ssm, b, f"cat {path}; echo 'from b' >> {path}")
    expect(seen == "from a", "server B reads the file that server A wrote to EFS")
    expect(
        shell.run(ssm, a, f"cat {path}") == "from a\nfrom b",
        "server A sees the line that server B added",
    )
    worked, _, errors = shell.try_run(ssm, b, shell.mount_efs_without_tls(file_system, REGION))
    expect(
        not worked and "access denied" in errors.lower(),
        "EFS works over TLS and refuses the same server without it",
    )


def check_one_server_one_zone(ec2, out: dict) -> None:
    """Uses a short-lived third server, in the same zone as server A."""
    a, b = out["server_a"], out["server_b"]
    details = ec2.describe_instances(InstanceIds=[a])["Reservations"][0]["Instances"][0]

    def disk(name: str, delete: bool) -> dict:
        ebs = {"VolumeSize": 1, "VolumeType": "gp3", "Encrypted": True}
        return {"DeviceName": name, "Ebs": ebs | {"DeleteOnTermination": delete}}

    # No security group is named, so it gets the default one and cannot block 'terraform destroy'.
    helper = ec2.run_instances(
        ImageId=details["ImageId"],
        InstanceType="t4g.nano",
        SubnetId=details["SubnetId"],
        MinCount=1,
        MaxCount=1,
        MetadataOptions={"HttpTokens": "required"},
        BlockDeviceMappings=[disk("/dev/sdf", True), disk("/dev/sdg", False)],
        TagSpecifications=[
            {"ResourceType": kind, "Tags": as_list(TAGS | {"Name": "de-labs-helper"})}
            for kind in ("instance", "volume")
        ],
    )["Instances"][0]["InstanceId"]
    ec2.get_waiter("instance_running").wait(InstanceIds=[helper])
    expect(
        attach(ec2, out["volume_id"], helper, "/dev/sdh") == "VolumeInUse",
        "a volume that server A uses cannot be attached to a second server in the same zone",
    )

    running = ec2.describe_instances(InstanceIds=[helper])["Reservations"][0]["Instances"][0]
    disks = {d["DeviceName"]: d["Ebs"] for d in running["BlockDeviceMappings"]}
    root = disks[running["RootDeviceName"]]
    expect(root["DeleteOnTermination"], "a root volume is set to be deleted with its server")
    dropped, kept = disks["/dev/sdf"]["VolumeId"], disks["/dev/sdg"]["VolumeId"]
    ec2.terminate_instances(InstanceIds=[helper])
    ec2.get_waiter("instance_terminated").wait(InstanceIds=[helper])
    wait_until(
        lambda: {volume_state(ec2, v) for v in (root["VolumeId"], dropped)} == {"deleted"},
        "the volumes of the terminated server to disappear",
    )
    expect(
        volume_state(ec2, kept) == "available",
        "after termination only the volume with delete-on-termination off is left",
    )

    expect(attach(ec2, kept, a, "/dev/sdg") is None, "that volume can be attached to server A")
    expect(detach(ec2, kept), "and detached again")
    expect(
        attach(ec2, kept, b, "/dev/sdg") == "InvalidVolume.ZoneMismatch",
        "but not to server B, which is in another zone",
    )


def check_growth(ssm, ec2, out: dict, path: str, checksum: str) -> None:
    server, volume = out["server_a"], out["volume_id"]
    old = ec2.describe_volumes(VolumeIds=[volume])["Volumes"][0]["Size"]
    before = int(shell.run(ssm, server, shell.file_system_size()))
    ec2.modify_volume(VolumeId=volume, Size=old + 1)

    def usable() -> bool:
        reply = ec2.describe_volumes_modifications(
            Filters=[{"Name": "volume-id", "Values": [volume]}]
        )
        change = next(iter(reply["VolumesModifications"]), None)
        if change is None:  # not visible yet
            return False
        if change["ModificationState"] == "failed":
            raise SystemExit(f"FAILED: {change.get('StatusMessage')}")
        # The new size can be used while AWS is still optimizing the volume.
        return change["TargetSize"] == old + 1 and change["ModificationState"] != "modifying"

    wait_until(usable, "the larger volume", timeout=900, interval=5)
    grown = shell.run(ssm, server, shell.grow_file_system(volume, (old + 1) * GIB))
    disk_only, both = map(int, grown.split())
    expect(
        disk_only == before,
        f"the volume grew from {old} to {old + 1} GiB in use, but its file system did not",
    )
    expect(both > before + GIB // 2, "xfs_growfs made the file system use the new space")
    expect(
        shell.run(ssm, server, shell.checksum(path)) == checksum,
        "the file on it is unchanged",
    )


def main() -> None:
    out = terraform_outputs(Path(__file__).parent)
    ec2 = boto3.client("ec2", region_name=REGION)
    ssm = boto3.client("ssm", region_name=REGION)
    backup = boto3.client("backup", region_name=REGION)
    dynamodb = boto3.client("dynamodb", region_name=REGION)
    tables = boto3.resource("dynamodb", region_name=REGION)
    cleaner = Cleaner(
        backup=backup,
        ec2=ec2,
        dynamodb=dynamodb,
        vault=out["vault_name"],
        servers=[out["server_a"], out["server_b"]],
        data_volume=out["volume_id"],
        sources=[out["table_arn"], out["volume_arn"]],
    )
    with always_clean(cleaner):
        demo(out, ec2, ssm, backup, dynamodb, tables, cleaner)
    print("\nAll checks passed.")


def demo(out: dict, ec2, ssm, backup, dynamodb, tables, cleaner: Cleaner) -> None:
    # New names every time, so that nothing left by an earlier run can make a check pass.
    run_id = uuid.uuid4().hex[:8]
    server_a, server_b, volume = out["server_a"], out["server_b"], out["volume_id"]
    vault, role = out["vault_name"], out["backup_role_arn"]

    # Put data in the table and on the disk, and start both backups early because they are slow.
    table = tables.Table(out["table_name"])
    items = ops.to_items(store_module.generate(orders=500).orders)
    ops.load(table, items)
    expect(
        not any(ops.differences(items, ops.read_table(table)).values()),
        f"the table holds {len(items)} orders",
    )
    table_backup = ops.start_backup(backup, vault, role, out["table_arn"], TAGS)
    shell.wait_online(ssm, [server_a, server_b])
    print("both servers answer through Systems Manager")
    shell.run(ssm, server_a, shell.prepare_disk(volume))
    path = f"{shell.EBS_PATH}/{run_id}.bin"
    checksum = shell.run(ssm, server_a, shell.write_random_file(path, FILE_MB))
    size = ec2.describe_volumes(VolumeIds=[volume])["Volumes"][0]["Size"]
    volume_backup = ops.start_backup(backup, vault, role, out["volume_arn"], TAGS)

    check_plan(out)
    check_efs(ssm, ec2, out, run_id)
    check_one_server_one_zone(ec2, out)

    print("waiting for the backups")
    table_point = ops.wait_for_backup(backup, table_backup, "the table")
    volume_point = ops.wait_for_backup(backup, volume_backup, "the volume")
    expect(True, "both on-demand backups completed")

    ops.damage(table, items, delete=100, change=50)
    damaged = {"missing": 100, "changed": 50, "added": 0}
    expect(
        ops.differences(items, ops.read_table(table)) == damaged,
        "an accident deleted 100 orders and changed 50",
    )
    new_name = RESTORED_TABLE_PREFIX + run_id
    table_restore = ops.start_table_restore(backup, table_point, role, new_name)
    cleaner.restore_jobs.add(table_restore)
    volume_restore = ops.start_volume_restore(backup, volume_point, role, out["zone_b"], size)
    cleaner.restore_jobs.add(volume_restore)

    # The volume is grown only now, so that no backup is running at the same time.
    check_growth(ssm, ec2, out, path, checksum)

    print("waiting for the restores; they can take from minutes to over an hour")
    copy = ops.wait_for_restore(backup, volume_restore, "the volume").split("/")[-1]
    code = attach(ec2, copy, server_b, "/dev/sdf")
    expect(code is None, "the restored volume is in the other zone, attached to server B")
    restored_sum = shell.run(ssm, server_b, shell.checksum_on_other_disk(copy, f"{run_id}.bin"))
    expect(restored_sum == checksum, f"its {FILE_MB} MB file has the original checksum")

    table_arn = ops.wait_for_restore(backup, table_restore, "the table")
    dynamodb.tag_resource(ResourceArn=table_arn, Tags=as_list(TAGS))
    restored = ops.read_table(tables.Table(new_name))
    expect(
        not any(ops.differences(items, restored).values()),
        f"the restored table holds all {len(items)} original orders, item by item",
    )
    expect(
        ops.differences(items, ops.read_table(table)) == damaged,
        "the damaged table is as it was: a restore makes a new table and replaces nothing",
    )


if __name__ == "__main__":
    main()
