"""The steps of the demo that talk to CodeBuild, ECS and Batch."""

import hashlib
import io
import zipfile
from pathlib import Path

import boto3

from labs_common.checks import error_code, wait_until

HERE = Path(__file__).parent
CLEANING = HERE.parent / "09-lambda-file-pipeline/functions/clean_orders.py"
FINAL = {"SUCCEEDED", "FAILED"}


def context_files() -> dict[str, Path]:
    """Everything the image is made of. clean_orders.py is the file of project 09, not a copy."""
    names = ("Dockerfile", "buildspec.yml", "job.py", "requirements.txt")
    return {"clean_orders.py": CLEANING} | {name: HERE / "container" / name for name in names}


def image_tag() -> str:
    """A name for exactly this content. Terraform computes the same one in image.tf."""
    files = context_files()
    hashes = [hashlib.sha256(files[name].read_bytes()).hexdigest() for name in sorted(files)]
    return hashlib.sha256("".join(hashes).encode()).hexdigest()[:12]


def context_zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, path in context_files().items():
            archive.write(path, name)
    return out.getvalue()


class Containers:
    def __init__(self, out: dict, region: str):
        self.out = out
        self.s3, self.ecr, self.ecs, self.batch, self.builds, self.logs = (
            boto3.client(name, region_name=region)
            for name in ("s3", "ecr", "ecs", "batch", "codebuild", "logs")
        )

    def image(self) -> dict | None:
        """The image in the registry, or None if it was not built yet."""
        repository, _, tag = self.out["image"].split("/", 1)[1].partition(":")
        found = {}

        def look() -> None:
            request = {"repositoryName": repository, "imageIds": [{"imageTag": tag}]}
            found.update(self.ecr.describe_images(**request)["imageDetails"][0])

        code = error_code(look)
        if code not in (None, "ImageNotFoundException"):
            raise SystemExit(f"FAILED: could not look for the image: {code}")
        return found or None

    def build(self) -> dict:
        """Let CodeBuild make the image, and wait for it."""
        key = self.out["build_source"]
        self.s3.put_object(Bucket=self.out["bucket"], Key=key, Body=context_zip())
        build_id = self.builds.start_build(projectName=self.out["build_project"])["build"]["id"]

        def ended() -> dict | None:
            build = self.builds.batch_get_builds(ids=[build_id])["builds"][0]
            return build if build["buildComplete"] else None

        build = wait_until(ended, "the image to be built", timeout=900, interval=5)
        if build["buildStatus"] != "SUCCEEDED":
            where = build["logs"]
            for line in self.log_lines(where["groupName"], where["streamName"])[-30:]:
                print(f"    {line}")
        return build

    def log_lines(self, group: str, stream: str) -> list[str]:
        events = []

        def read() -> None:
            page = self.logs.get_log_events(
                logGroupName=group, logStreamName=stream, startFromHead=True
            )
            events.extend(event["message"].rstrip() for event in page["events"])

        code = error_code(read)
        if code not in (None, "ResourceNotFoundException"):
            raise SystemExit(f"FAILED: could not read the log: {code}")
        return events

    def task_log(self, task: dict) -> list[str]:
        """What a task printed. The log can be a few seconds behind the task."""
        stream = f"task/job/{task['taskArn'].rsplit('/', 1)[1]}"
        return wait_until(
            lambda: self.log_lines(self.out["log_group"], stream), "the log", timeout=60
        )

    def start_task(self, definition: str, command: list[str]) -> str:
        """Start one container on Fargate and return its ARN."""
        reply = self.ecs.run_task(
            cluster=self.out["cluster"],
            taskDefinition=definition,
            launchType="FARGATE",
            networkConfiguration={
                "awsvpcConfiguration": {
                    "subnets": self.out["subnets"],
                    "securityGroups": [self.out["security_group"]],
                    "assignPublicIp": "ENABLED",
                }
            },
            overrides={"containerOverrides": [{"name": "job", "command": command}]},
        )
        if not reply["tasks"]:
            raise SystemExit(f"FAILED: ECS did not start the task: {reply['failures']}")
        return reply["tasks"][0]["taskArn"]

    def wait_for_tasks(self, arns: list[str]) -> list[dict]:
        """Wait until all tasks have stopped. The answers are in the order of the ARNs."""

        def stopped() -> list[dict]:
            tasks = self.ecs.describe_tasks(cluster=self.out["cluster"], tasks=arns)["tasks"]
            by_arn = {task["taskArn"]: task for task in tasks}
            if len(by_arn) < len(arns) or any(t["lastStatus"] != "STOPPED" for t in tasks):
                return []
            return [by_arn[arn] for arn in arns]

        return wait_until(stopped, "the containers to stop", timeout=600, interval=5)

    def submit(self, name: str, command: list[str], size: int | None = None) -> str:
        """Give Batch a job, or an array of them."""
        return self.batch.submit_job(
            jobName=name,
            jobQueue=self.out["job_queue"],
            jobDefinition=self.out["job_definition"],
            containerOverrides={"command": command},
            **({"arrayProperties": {"size": size}} if size else {}),
        )["jobId"]

    def wait_for_jobs(self, ids: list[str], timeout: float = 900) -> list[dict]:
        def ended() -> list[dict]:
            jobs = {job["jobId"]: job for job in self.batch.describe_jobs(jobs=ids)["jobs"]}
            if len(jobs) < len(ids) or any(job["status"] not in FINAL for job in jobs.values()):
                return []
            return [jobs[job_id] for job_id in ids]

        return wait_until(ended, "the Batch jobs", timeout=timeout, interval=5)
