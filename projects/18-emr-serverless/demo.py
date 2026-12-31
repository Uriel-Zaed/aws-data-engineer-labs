"""One customer slows a Spark job down, and three ways to solve it: make demo P=18"""

import gzip
import io
import json
import time
from pathlib import Path

import boto3
import pandas as pd

from labs_common.checks import expect, terraform_outputs, wait_until
from labs_common.store import generate

REGION = "us-east-1"
ORDERS = 1_000_000
HASHES = 150  # the work for each order
CONF = {
    "spark.driver.cores": "2",
    "spark.driver.memory": "6g",
    "spark.executor.cores": "4",
    "spark.executor.memory": "12g",
    "spark.executor.instances": "3",
    # For a fair comparison: always three workers, and all of them from the beginning
    "spark.dynamicAllocation.enabled": "false",
    "spark.scheduler.minRegisteredResourcesRatio": "1.0",
    "spark.scheduler.maxRegisteredResourcesWaitingTime": "300s",
    "spark.locality.wait": "0s",
}
PRICES = {"vCPUHour": 0.042094, "memoryGBHour": 0.004628, "storageGBHour": 0.000111}  # ARM


def parquet(frame: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    frame.to_parquet(buffer, index=False)
    return buffer.getvalue()


def expected(orders: pd.DataFrame, customers: pd.DataFrame) -> dict[str, list[int]]:
    """Orders and cents for each country, calculated without Spark."""
    joined = orders.merge(customers, on="customer_id").groupby("country")["total_cents"]
    return {c: [int(n), int(cents)] for c, n, cents in joined.agg(["count", "sum"]).itertuples()}


def share(result: dict) -> float:
    """How much of the work the busiest partition had."""
    return result["partitions"][0] / sum(result["partitions"])


def totals(result: dict) -> dict[str, list[int]]:
    return {country: values[:2] for country, values in result["countries"].items()}


def price(billed: dict) -> float:
    return sum(billed.get(unit, 0) * dollars for unit, dollars in PRICES.items())


class Lab:
    def __init__(self, out: dict):
        self.out, self.bucket, self.application = out, out["bucket"], out["application"]
        self.emr = boto3.client("emr-serverless", region_name=REGION)
        self.s3 = boto3.client("s3", region_name=REGION)

    def state(self) -> str:
        reply = self.emr.get_application(applicationId=self.application)
        return reply["application"]["state"]

    def upload(self, name: str, frame: pd.DataFrame) -> None:
        self.s3.put_object(
            Bucket=self.bucket, Key=f"input/{name}/{name}.parquet", Body=parquet(frame)
        )

    def run(self) -> dict:
        """Run the job and return what AWS says about it."""
        folder = f"s3://{self.bucket}"
        job = self.emr.start_job_run(
            applicationId=self.application,
            executionRoleArn=self.out["job_role"],
            executionTimeoutMinutes=20,  # the default is 12 hours
            jobDriver={
                "sparkSubmit": {
                    "entryPoint": self.out["script"],
                    "entryPointArguments": [f"{folder}/input", f"{folder}/output", str(HASHES)],
                    "sparkSubmitParameters": " ".join(f"--conf {k}={v}" for k, v in CONF.items()),
                }
            },
        )["jobRunId"]
        start, last = time.monotonic(), None

        def finished() -> dict | None:
            nonlocal last
            run = self.emr.get_job_run(applicationId=self.application, jobRunId=job)["jobRun"]
            if run["state"] != last:
                last = run["state"]
                print(f"    {last} after {time.monotonic() - start:.0f} seconds")
            if last in ("FAILED", "CANCELLED"):
                raise RuntimeError(f"{run.get('stateDetails')}\n{self.log(job)}")
            return run if last == "SUCCESS" else None

        return wait_until(finished, "the job", timeout=1500, interval=5)

    def log(self, job: str) -> str:
        """The end of what the driver printed."""
        prefix = f"logs/applications/{self.application}/jobs/{job}/SPARK_DRIVER/stderr.gz"
        found = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=prefix).get("Contents", [])
        texts = [self.s3.get_object(Bucket=self.bucket, Key=o["Key"])["Body"].read() for o in found]
        return "\n".join(gzip.decompress(text).decode()[-3000:] for text in texts)

    def report(self) -> dict:
        listing = self.s3.list_objects_v2(Bucket=self.bucket, Prefix="output/part-")
        key = listing["Contents"][0]["Key"]
        return json.loads(self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read())


def check_report(report: dict, truth: dict[str, list[int]]) -> None:
    ways = ("plain", "salted", "adaptive", "broadcast")
    print(f"Spark {report['spark']} joined {report['orders']:,} orders with their customers")
    for way in ways:
        result = report[way]
        print(
            f"    {way:<9} {result['seconds']:5.1f} seconds, {len(result['partitions'])} partitions"
            f", the busiest had {share(result):.0%} of the orders"
        )
    plain = report["plain"]
    expect(
        all(totals(report[way]) == truth for way in ways),
        "all four ways find the right orders and revenue for every country",
    )
    expect(
        all(report[way]["countries"] == plain["countries"] for way in ways),
        "and the same suspicious orders",
    )
    expect(
        share(plain) > 0.25,
        "plain: the biggest customer has 25% of all orders, and they all go to one partition",
    )
    reasons = {
        "salted": "salting spreads this customer over many partitions",
        "adaptive": "Spark can split such a partition by itself, without a change to the code",
        "broadcast": "without a shuffle, it does not matter whose orders they are",
    }
    for way, reason in reasons.items():
        times = plain["seconds"] / report[way]["seconds"]
        expect(
            share(report[way]) < 0.12 and times > 1.4, f"{way}: {times:.1f} times faster, {reason}"
        )


def main() -> None:
    lab = Lab(terraform_outputs(Path(__file__).parent))
    store = generate(ORDERS)
    orders = store.orders[["order_id", "customer_id", "total_cents"]]
    lab.upload("orders", orders)
    lab.upload("customers", store.customers[["customer_id", "country"]])

    print("starting the job. The application starts by itself")
    expect(lab.state() == "CREATED", "until now the application has never run, and costs nothing")
    job = lab.run()
    check_report(lab.report(), expected(orders, store.customers))

    # AWS adds up the bill shortly after the end of the job
    def billed() -> dict | None:
        run = lab.emr.get_job_run(applicationId=lab.application, jobRunId=job["jobRunId"])
        return run["jobRun"].get("billedResourceUtilization")

    bill = wait_until(billed, "the bill", timeout=300, interval=5)
    print(f"    billed: {bill}")
    expect(price(bill) < 0.20, f"AWS bills ${price(bill):.3f} for the job, only while it ran")
    wait_until(lambda: lab.state() == "STOPPED", "the application to stop", timeout=420, interval=5)
    expect(True, "after a minute without a job, the application stops by itself")
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
