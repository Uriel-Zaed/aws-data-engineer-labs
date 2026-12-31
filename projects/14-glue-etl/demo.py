"""Send good and bad deliveries through a Glue workflow: make demo P=14"""

import json
from pathlib import Path

import boto3
import deliveries

from labs_common.athena import Athena
from labs_common.checks import expect, terraform_outputs, wait_until
from labs_common.store import generate

REGION = "us-east-1"
ORDERS = 2_000
USD_PER_DPU_HOUR = 0.308  # Glue 6.0 on x86 in us-east-1
DPUS = 2  # two workers of the type G.1X
TABLE = """
SELECT order_id, customer_id, date_format(ordered_at, '%Y-%m-%d %H:%i:%s') AS ordered_at,
       status, total_cents, month
FROM orders
ORDER BY order_id
"""


class Lab:
    def __init__(self, out: dict):
        self.out = out
        self.s3 = boto3.client("s3", region_name=REGION)
        self.glue = boto3.client("glue", region_name=REGION)
        self.athena = Athena(boto3.Session(region_name=REGION), out["database"], out["workgroup"])
        self.seconds = 0

    def deliver(self, name: str, body: bytes) -> None:
        self.s3.put_object(Bucket=self.out["bucket"], Key=f"raw/orders/{name}", Body=body)

    def files(self, prefix: str) -> dict[str, str]:
        """The files below a prefix, with the time each was written."""
        found = self.s3.list_objects_v2(Bucket=self.out["bucket"], Prefix=prefix)
        return {item["Key"]: str(item["LastModified"]) for item in found.get("Contents", [])}

    def run(self) -> dict:
        """Run the workflow once. Returns its state, what its jobs did, and their notes."""
        name = self.out["workflow"]

        def started() -> str | None:
            # A finished run can count as running for a little longer, and only one may run.
            try:
                return self.glue.start_workflow_run(Name=name)["RunId"]
            except self.glue.exceptions.ConcurrentRunsExceededException:
                return None

        run_id = wait_until(started, "the previous run to make room", timeout=300, interval=10)

        def ended() -> dict | None:
            run = self.glue.get_workflow_run(Name=name, RunId=run_id, IncludeGraph=True)["Run"]
            return run if run["Status"] not in ("RUNNING", "STOPPING") else None

        run = wait_until(ended, "the workflow", timeout=1200, interval=10)
        # The graph lists the job runs that belong to this workflow run.
        jobs = {}
        for node in run["Graph"]["Nodes"]:
            for found in node.get("JobDetails", {}).get("JobRuns", []):
                jobs[node["Name"].removeprefix("de-labs-")] = found
                self.seconds += max(60, found["ExecutionTime"])
        states = {job: found["JobRunState"] for job, found in jobs.items()}
        times = {job: found["ExecutionTime"] for job, found in jobs.items()}
        print(f"    workflow {run['Status']}, jobs {states}, seconds {times}")
        for job, found in jobs.items():
            if found["JobRunState"] != "SUCCEEDED":
                print(f"    {job} says: {found.get('ErrorMessage', '')[:200]}")
        notes = self.glue.get_workflow_run_properties(Name=name, RunId=run_id)["RunProperties"]
        return {"id": run_id, "status": run["Status"], "states": states, "notes": notes}


def table(orders) -> list[dict]:
    """What the finished table should hold."""
    return [{**row, "month": row["ordered_at"][:7]} for row in deliveries.records(orders)]


SUCCESS = {"clean": "SUCCEEDED", "publish": "SUCCEEDED"}


def check_first(lab: Lab, first) -> None:
    print("a messy delivery arrives, and the workflow starts")
    lab.deliver("first.json", deliveries.messy(first))
    run = lab.run()
    expect(run["states"] == SUCCESS, "the second job started after the first one succeeded")
    expect(
        lab.athena.run(TABLE).rows == table(first),
        "every good order is in the table once, also those whose amount arrived as text",
    )
    months = {key.split("/")[2] for key in lab.files("curated/orders/month=")}
    expect(
        months == {f"month={row['month']}" for row in table(first)},
        "the job created the table and its partitions in the catalog, without a crawler",
    )
    reasons = []
    for key in lab.files(f"rejected/{run['id']}/"):
        body = lab.s3.get_object(Bucket=lab.out["bucket"], Key=key)["Body"].read().decode()
        reasons += [json.loads(line)["problem"] for line in body.splitlines()]
    expect(
        sorted(reasons) == sorted([*(why for _, why in deliveries.WRONG), "duplicate order_id"]),
        f"{len(reasons)} wrong rows were set aside, each with its reason",
    )


def check_nothing_new(lab: Lab) -> None:
    print("the workflow runs again, although nothing arrived")
    before = lab.files("curated/")
    run = lab.run()
    expect(
        run["states"] == SUCCESS and run["notes"].get("rows") == "0",
        "the bookmark knows that the file was read already",
    )
    expect(lab.files("curated/") == before, "nothing was written twice")


def check_quality(lab: Lab, first, second) -> None:
    print("a delivery arrives in dollars instead of cents")
    before = lab.files("curated/")
    lab.deliver("second.json", deliveries.in_dollars(second))
    run = lab.run()
    expect(
        run["states"] == {"clean": "SUCCEEDED", "publish": "FAILED"}
        and "Mean" in run["notes"].get("failed_rules", ""),
        "a rule about the average stops it, although every single row looked fine",
    )
    expect(lab.files("curated/") == before, "nothing of it reached the table")
    expect(
        run["status"] == "COMPLETED",
        "the workflow still calls itself COMPLETED, so always look at its jobs",
    )

    print("the shop sends the same file again, corrected")
    lab.deliver("second.json", deliveries.to_json(deliveries.records(second)))
    run = lab.run()
    expect(
        run["states"] == SUCCESS and run["notes"].get("rows") == str(len(second)),
        "the bookmark reads a file again when it has changed, and only that file",
    )
    expect(
        lab.athena.run(TABLE).rows == table(first) + table(second),
        "the table holds both deliveries, each order once",
    )


def main() -> None:
    orders = generate(orders=ORDERS).orders
    first, second = orders.iloc[: ORDERS // 2], orders.iloc[ORDERS // 2 :]
    lab = Lab(terraform_outputs(Path(__file__).parent))
    check_first(lab, first)
    check_nothing_new(lab)
    check_quality(lab, first, second)
    hours = lab.seconds * DPUS / 3600
    print(f"    all jobs together: {hours:.2f} DPU-hours, ${hours * USD_PER_DPU_HOUR:.2f}")
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
