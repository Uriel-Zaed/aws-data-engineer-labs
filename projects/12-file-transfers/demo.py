"""Receive files over SFTP and keep a copy in sync: make demo P=12"""

import tempfile
from pathlib import Path

import boto3
from sftp import Partner, fingerprint, host_keys, make_key

from labs_common import order_files as sample
from labs_common import store as store_module
from labs_common.checks import expect, terraform_outputs, wait_until

REGION = "us-east-1"
LATE = Path(sample.MESSY_KEY).name  # a name with a space and a plus


class Lab:
    def __init__(self, out: dict, folder: Path):
        self.out, self.folder = out, folder
        self.s3, self.transfer, self.datasync, self.logs = (
            boto3.client(name, region_name=REGION)
            for name in ("s3", "transfer", "datasync", "logs")
        )

    def objects(self, bucket: str, prefix: str) -> dict[str, dict]:
        """The files below a prefix. Names that end with / are only markers for folders."""
        found = self.s3.list_objects_v2(Bucket=self.out[bucket], Prefix=prefix)
        items = {item["Key"].removeprefix(prefix): item for item in found.get("Contents", [])}
        return {name: item for name, item in items.items() if name and not name.endswith("/")}

    def contents(self, bucket: str, prefix: str) -> dict[str, bytes]:
        return {
            name: self.s3.get_object(Bucket=self.out[bucket], Key=item["Key"])["Body"].read()
            for name, item in self.objects(bucket, prefix).items()
        }

    def landed(self) -> dict[str, bytes]:
        return self.contents("landing_bucket", "partners/")

    def copied(self) -> dict[str, bytes]:
        return self.contents("lake_bucket", "from-partners/")

    def write(self, name: str, body: bytes) -> str:
        """Put a file on this computer, and return its path in quotes for sftp."""
        path = self.folder / name
        path.write_bytes(body)
        return f'"{path}"'

    def sync(self) -> dict:
        """Run the DataSync task once."""
        arn = self.datasync.start_task_execution(TaskArn=self.out["task_arn"])["TaskExecutionArn"]

        def ended() -> dict | None:
            run = self.datasync.describe_task_execution(TaskExecutionArn=arn)
            return run if run["Status"] in ("SUCCESS", "ERROR") else None

        run = wait_until(ended, "DataSync", timeout=900, interval=5)
        if run["Status"] == "ERROR":
            raise SystemExit(f"FAILED: DataSync: {run['Result']}")
        seconds = run["Result"].get("TotalDuration", 0) / 1000
        print(f"    {run['BytesTransferred']:,} bytes copied, {seconds:.0f} seconds")
        return run


def meet(lab: Lab) -> dict[str, Partner]:
    """Exchange keys: the partners check the server, and the server learns their public keys."""
    host, server = lab.out["endpoint"], lab.out["server_id"]
    shown = wait_until(lambda: host_keys(host), "the SFTP server to answer", timeout=300)
    known = lab.transfer.list_host_keys(ServerId=server)["HostKeys"]
    real = {key["Fingerprint"].rstrip("=") for key in known}
    expect(
        {fingerprint(line) for line in shown} <= real,
        "the server shows the key that AWS says it has, so nobody sits in between",
    )
    known_hosts = lab.folder / "known_hosts"
    known_hosts.write_text("\n".join(shown) + "\n")

    partners = {}
    for name in ("alpha", "beta"):
        key = lab.folder / f"key-{name}"
        public = make_key(key)
        lab.transfer.import_ssh_public_key(ServerId=server, UserName=name, SshPublicKeyBody=public)
        partners[name] = Partner(name, host, key, known_hosts)
    for partner in partners.values():
        wait_until(lambda p=partner: p.run("pwd")[0], f"the key of {partner.name}", timeout=120)
    return partners


def check_delivery(lab: Lab, partners: dict[str, Partner], files: dict[str, bytes]) -> None:
    *finished, last = files
    puts = [f"put {lab.write(name, files[name])} {name}" for name in finished]
    # The last file is still on its way: by convention it has another name until it is complete.
    puts.append(f"put {lab.write(last, files[last])} {last}.part")
    worked, output = partners["alpha"].run(*puts)
    expect(worked, "partner alpha delivers files with the ordinary sftp program")
    late = sample.messy_file()
    worked, output = partners["beta"].run(f'put {lab.write(LATE, late)} "{LATE}"')
    if not worked:
        print(f"    {output}")
    expected = {f"alpha/{name}": files[name] for name in finished}
    expected |= {f"alpha/{last}.part": files[last], f"beta/{LATE}": late}
    expect(lab.landed() == expected, "every file is an object in S3, unchanged to the last byte")


def check_isolation(lab: Lab, partners: dict[str, Partner], files: dict[str, bytes]) -> None:
    alpha, beta = partners["alpha"], partners["beta"]
    _, where = beta.run("pwd")
    _, seen = beta.run("ls -1")
    expect(
        where == "Remote working directory: /" and seen == LATE,
        "partner beta sees their own folder as the whole disk",
    )
    first = next(iter(files))
    target = lab.folder / "stolen"
    tries = [f"get {path} {target}" for path in (f"../alpha/{first}", f"/partners/alpha/{first}")]
    expect(
        not any(beta.run(command)[0] for command in tries) and not target.exists(),
        "beta cannot fetch a file of alpha",
    )
    before = lab.landed()
    deleted, _ = alpha.run(f"rm {first}")
    expect(not deleted and lab.landed() == before, "what was delivered cannot be deleted")

    stranger = lab.folder / "key-stranger"
    make_key(stranger)
    for key, claim in (
        (stranger, "an unknown key is refused"),
        (beta.key, "the key of beta does not open the account of alpha"),
    ):
        entered, output = Partner("alpha", alpha.host, key, alpha.known_hosts, alpha.port).run("ls")
        expect(not entered and "Permission denied" in output, claim)


def check_copy(lab: Lab, partners: dict[str, Partner], files: dict[str, bytes]) -> None:
    def wanted() -> dict[str, bytes]:
        return {name: body for name, body in lab.landed().items() if not name.endswith(".part")}

    print("DataSync copies for the first time")
    lab.sync()
    copied = lab.copied()
    expect(
        copied == wanted() and len(copied) == len(files),
        "the copy holds every finished file, and not the one still being uploaded",
    )

    print("DataSync runs again, although nothing changed")
    before = lab.objects("lake_bucket", "from-partners/")
    run = lab.sync()
    expect(
        run["BytesTransferred"] == 0 and lab.objects("lake_bucket", "from-partners/") == before,
        "a second run copies nothing",
    )

    first, second, *_, last = files
    corrected = files[first].replace(b"pending", b"shipped")
    worked, output = partners["alpha"].run(
        f"put {lab.write(first, corrected)} {first}", f"rename {last}.part {last}"
    )
    if not worked:
        print(f"    {output}")
    expect(worked, "alpha replaces a file, and gives the last one its final name")
    lab.s3.delete_object(Bucket=lab.out["landing_bucket"], Key=f"partners/alpha/{second}")

    print("DataSync runs after one file was changed, one finished and one deleted")
    lab.sync()
    after, copied = lab.objects("lake_bucket", "from-partners/"), lab.copied()
    expect(
        copied == wanted()
        and copied[f"alpha/{first}"] == corrected
        and f"alpha/{last}" in copied
        and f"alpha/{second}" not in copied,
        "the copy follows all three changes",
    )
    same = [name for name in after if after[name] == before.get(name)]
    expect(len(same) == len(files) - 2, f"the other {len(same)} files were not written again")


def check_log(lab: Lab, files: dict[str, bytes]) -> None:
    first = next(iter(files))

    def complete() -> bool:
        pages = lab.logs.get_paginator("filter_log_events")
        found = pages.paginate(logGroupName=lab.out["log_group"])
        text = "\n".join(event["message"] for page in found for event in page["events"])
        return f"alpha/{first}" in text and "AUTH_FAILURE" in text

    expect(
        wait_until(complete, "the log", timeout=300, interval=10),
        "the log in CloudWatch names the delivered files and the refused sign-ins",
    )


def main() -> None:
    orders = store_module.generate(orders=2_000).orders
    files = {Path(key).name: body for key, body in sample.split(orders, 4).items()}
    with tempfile.TemporaryDirectory() as folder:
        lab = Lab(terraform_outputs(Path(__file__).parent), Path(folder))
        partners = meet(lab)
        check_delivery(lab, partners, files)
        check_isolation(lab, partners, files)
        check_copy(lab, partners, files)
        check_log(lab, files)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
