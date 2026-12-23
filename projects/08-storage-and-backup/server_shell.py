"""Run shell scripts on the servers through Systems Manager, and the scripts themselves."""

from labs_common.checks import error_code, wait_until

EBS_PATH = "/mnt/ebs"
EFS_PATH = "/mnt/efs"
RUNNING = {"Pending", "InProgress", "Delayed", "Cancelling"}


def wait_online(ssm, instance_ids: list[str]) -> None:
    """A new server shows up in Systems Manager once its agent has started and signed in."""

    def online() -> bool:
        reply = ssm.describe_instance_information(
            Filters=[{"Key": "InstanceIds", "Values": instance_ids}]
        )
        found = {i["InstanceId"] for i in reply["InstanceInformationList"] if is_online(i)}
        return found == set(instance_ids)

    wait_until(online, "the servers to report to Systems Manager", timeout=600, interval=10)


def is_online(information: dict) -> bool:
    return information["PingStatus"] == "Online"


def try_run(ssm, instance_id: str, script: str, timeout: int = 300) -> tuple[bool, str, str]:
    """Run a script as root. Returns whether it succeeded, its output and its errors."""
    command_id = ssm.send_command(
        InstanceIds=[instance_id],
        DocumentName="AWS-RunShellScript",
        Parameters={
            "commands": ["#!/bin/bash\nset -euo pipefail\n" + script],
            "executionTimeout": [str(timeout)],
        },
    )["Command"]["CommandId"]
    reply = {}

    def finished() -> bool:
        def call() -> None:
            reply.update(ssm.get_command_invocation(CommandId=command_id, InstanceId=instance_id))

        code = error_code(call)
        if code not in (None, "InvocationDoesNotExist"):  # not visible yet
            raise RuntimeError(f"cannot read the result of a command: {code}")
        return code is None and reply["Status"] not in RUNNING

    wait_until(finished, "a command on a server", timeout=timeout + 60, interval=2)
    return (
        reply["Status"] == "Success",
        reply["StandardOutputContent"].strip(),
        reply["StandardErrorContent"].strip(),
    )


def run(ssm, instance_id: str, script: str, timeout: int = 300) -> str:
    """Run a script that has to work, and return its output."""
    worked, output, errors = try_run(ssm, instance_id, script, timeout)
    if not worked:
        raise SystemExit(f"FAILED: a command on {instance_id} did not work\n{output}\n{errors}")
    return output


def device(volume_id: str) -> str:
    """Linux may name the disk anything, but this link always contains the volume ID."""
    return "/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_" + volume_id.replace("-", "")


def wait_for_device(volume_id: str) -> str:
    dev = device(volume_id)
    return f"for i in $(seq 30); do [ -e {dev} ] && break; sleep 2; done; [ -e {dev} ]\n"


def prepare_disk(volume_id: str) -> str:
    """A new volume is a bare disk. It needs a file system (only once) and a mount point."""
    dev = device(volume_id)
    return wait_for_device(volume_id) + (
        f"blkid {dev} >/dev/null || mkfs.xfs -q {dev}\n"
        f"mkdir -p {EBS_PATH}\n"
        f"mountpoint -q {EBS_PATH} || mount {dev} {EBS_PATH}\n"
    )


def write_random_file(path: str, megabytes: int) -> str:
    """Write a file, force it to disk and print its checksum."""
    return (
        f"dd if=/dev/urandom of={path} bs=1M count={megabytes} status=none\n"
        f"sync -f {path}\n" + checksum(path)
    )


def checksum(path: str) -> str:
    return f"sha256sum {path} | cut -d' ' -f1\n"


def file_system_size() -> str:
    return f"df --output=size -B1 {EBS_PATH} | tail -1 | tr -d ' '\n"


def grow_file_system(volume_id: str, disk_bytes: int) -> str:
    """Print the file system's size after the disk has grown, and again after xfs_growfs."""
    dev = device(volume_id)
    size = f"$(blockdev --getsize64 {dev})"
    return (
        f"for i in $(seq 60); do [ {size} -ge {disk_bytes} ] && break; sleep 2; done\n"
        f"[ {size} -ge {disk_bytes} ]\n"
        + file_system_size()
        + f"xfs_growfs {EBS_PATH} >/dev/null\n"
        + file_system_size()
    )


def checksum_on_other_disk(volume_id: str, name: str) -> str:
    """Mount a volume read-only, print a file's checksum, and always unmount it again."""
    return wait_for_device(volume_id) + (
        "where=$(mktemp -d)\n"
        f"mount -o ro {device(volume_id)} $where\n"
        "trap 'cd /; umount $where' EXIT\n" + checksum(f"$where/{name}")
    )


def mount_efs(file_system_id: str) -> str:
    """The mount helper adds TLS to NFS. Amazon Linux has it in its repository, not in the image."""
    return (
        "rpm -q amazon-efs-utils >/dev/null || dnf install -y -q amazon-efs-utils >/dev/null\n"
        f"mkdir -p {EFS_PATH}\n"
        "for i in $(seq 12); do\n"
        f"  mountpoint -q {EFS_PATH} && break\n"
        f"  timeout 60 mount -t efs -o tls {file_system_id}:/ {EFS_PATH} && break\n"
        "  sleep 10\n"  # the DNS name of a new mount target takes a moment
        "done\n"
        f"mountpoint -q {EFS_PATH}\n"
    )


def mount_efs_without_tls(file_system_id: str, region: str) -> str:
    source = f"{file_system_id}.efs.{region}.amazonaws.com:/"
    return (
        "where=$(mktemp -d)\n"
        f"timeout 60 mount -t nfs4 -o nfsvers=4.1,retry=0 {source} $where\n"
        "umount $where\n"
    )
