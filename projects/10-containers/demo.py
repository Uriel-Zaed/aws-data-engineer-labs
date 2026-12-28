"""Build an image, and run it on ECS Fargate and on AWS Batch: make demo P=10"""

import io
import json
from pathlib import Path

import pyarrow.parquet as pq
from demo_steps import Containers, image_tag

from labs_common import order_files as sample
from labs_common import store as store_module
from labs_common.checks import expect, terraform_outputs

REGION = "us-east-1"
FILES = 5
BAD_FILE = 65  # the exit code of job.py for a file that will never work
MANIFEST = "batch/files.json"
# Fargate on x86 in us-east-1: a quarter of a processor and half a GB of memory
USD_PER_HOUR = 0.25 * 0.04048 + 0.5 * 0.004445


def rows(run: Containers, key: str) -> list[dict]:
    body = run.s3.get_object(Bucket=run.out["bucket"], Key=key)["Body"].read()
    return pq.read_table(io.BytesIO(body)).to_pylist()


def keys(run: Containers, prefix: str) -> set[str]:
    found = run.s3.list_objects_v2(Bucket=run.out["bucket"], Prefix=prefix)
    return {item["Key"] for item in found.get("Contents", [])}


def summary(lines: list[str]) -> dict:
    """The line of JSON that the program prints for a file."""
    return next((json.loads(line) for line in lines if line.startswith("{")), {})


def check_image(run: Containers) -> None:
    expect(run.out["image"].endswith(f":{image_tag()}"), "the image tag belongs to this code")
    if run.image():
        print("the image is there already, so it is not built again")
    else:
        print("building the image, which takes a few minutes")
        build = run.build()
        expect(build["buildStatus"] == "SUCCEEDED", "CodeBuild made the image, without Docker here")
        seconds = (build["endTime"] - build["startTime"]).total_seconds()
        print(f"    build time: {seconds:.0f} seconds")
    image = run.image()
    expect(image is not None, "the image is in the registry (ECR) under its tag")
    print(f"    compressed size: {image['imageSizeInBytes'] / 1e6:.0f} MB")


def check_ecs(run: Containers) -> None:
    """Three containers at once, which differ only in their roles."""
    names = ("normal", "no-job-role", "no-execution-role")
    arns = [run.start_task(run.out["tasks"][name], [sample.MESSY_KEY]) for name in names]
    print("three containers are starting on Fargate")
    normal, no_job, no_execution = run.wait_for_tasks(arns)

    container = normal["containers"][0]
    printed = summary(run.task_log(normal)) if "startedAt" in normal else {}
    expect(
        container.get("exitCode") == 0 and (printed.get("good"), printed.get("bad")) == (3, 7),
        "a container on Fargate cleaned a file and stopped by itself",
    )
    expect(
        len(rows(run, "curated/orders/late orders+fixes.parquet")) == 3,
        "its result is in S3, from the same cleaning code as in project 09",
    )
    expect(printed["user_id"] != 0, "the program does not run as root")
    waited = (normal["startedAt"] - normal["createdAt"]).total_seconds()
    ran = (normal["stoppedAt"] - normal["startedAt"]).total_seconds()
    print(f"    {waited:.0f} seconds until it ran, then {ran:.0f} seconds until it had stopped")
    print(f"    a full hour of this size costs ${USD_PER_HOUR:.4f}")

    log = "\n".join(run.task_log(no_job)) if "startedAt" in no_job else ""
    expect(
        no_job["containers"][0].get("exitCode") == 1 and "NoCredentialsError" in log,
        "without a task role it starts, but our code may not use S3",
    )
    reason = no_execution.get("stoppedReason", "")
    expect(
        no_execution.get("stopCode") == "TaskFailedToStart"
        and "startedAt" not in no_execution
        and ("AccessDenied" in reason or "not authorized" in reason),
        "without rights for the execution role it never starts",
    )
    print(f"    ECS says: {reason[:110]}...")


def check_batch(run: Containers) -> None:
    orders = store_module.generate(orders=2_000).orders
    files = sample.split(orders, FILES) | {sample.BROKEN_KEY: sample.BROKEN}
    for key, body in files.items():
        run.s3.put_object(Bucket=run.out["bucket"], Key=key, Body=body)
    names = list(files)
    run.s3.put_object(Bucket=run.out["bucket"], Key=MANIFEST, Body=json.dumps(names).encode())

    array = run.submit("clean-all", ["--manifest", MANIFEST], size=len(names))
    unlucky = run.submit("fails-once", ["--fail-attempts", "1", sample.MESSY_KEY])
    print(
        f"Batch has an array of {len(names)} jobs, and one job that fails on purpose the first time"
    )
    parent, retried = run.wait_for_jobs([array, unlucky])
    jobs = run.wait_for_jobs([f"{array}:{index}" for index in range(len(names))])
    by_file = dict(zip(names, jobs, strict=True))
    broken = by_file.pop(sample.BROKEN_KEY)

    expect(
        all(job["status"] == "SUCCEEDED" for job in by_file.values()),
        f"{len(by_file)} jobs of the array each cleaned the file with their own number",
    )
    found = [
        row
        for key in by_file
        for row in rows(run, key.replace("incoming/", "curated/").replace(".csv", ".parquet"))
    ]
    expect(
        found == orders.to_dict("records"),
        f"all {len(found):,} orders arrived, each exactly once",
    )
    starts = [job["startedAt"] for job in by_file.values()]
    stops = [job["stoppedAt"] for job in by_file.values()]
    # Not a check: it depends on how quickly AWS finds capacity.
    print(f"    ran at the same time: {'yes' if max(starts) < min(stops) else 'only partly'}")

    codes = [attempt["container"].get("exitCode") for attempt in broken["attempts"]]
    expect(
        broken["status"] == "FAILED" and codes[-1] == BAD_FILE and codes.count(BAD_FILE) == 1,
        "the broken file failed and was not tried again, because of its exit code",
    )
    expect(
        parent["status"] == "FAILED" and not keys(run, "curated/orders/broken"),
        "one failed job marks the whole array as failed, and the others still finished",
    )
    codes = [attempt["container"].get("exitCode") for attempt in retried["attempts"]]
    expect(
        retried["status"] == "SUCCEEDED" and len(codes) >= 2 and codes[-1] == 0,
        "a job that failed once was started again by Batch and succeeded",
    )
    print(f"    exit codes of its attempts: {codes}")


def main() -> None:
    run = Containers(terraform_outputs(Path(__file__).parent), REGION)
    check_image(run)
    run.s3.put_object(Bucket=run.out["bucket"], Key=sample.MESSY_KEY, Body=sample.messy_file())
    check_ecs(run)
    check_batch(run)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
