"""Glue job 2: judge the draft as a whole, and publish it only if it passes.

A row can look fine alone and still be wrong. If a shop suddenly sends dollars instead of cents,
every single amount is a valid number, and only their average shows it.
"""

import sys

import boto3
import orders
from awsglue.context import GlueContext
from awsglue.dynamicframe import DynamicFrame
from awsglue.job import Job
from awsglue.utils import getResolvedOptions
from awsgluedq.transforms import EvaluateDataQuality
from pyspark.context import SparkContext

RULES = """Rules = [
    RowCount > 0,
    Completeness "problem" <= 0.1,
    Mean "total_cents" between 10000 and 200000
]"""

args = getResolvedOptions(
    sys.argv, ["JOB_NAME", "bucket", "database", "WORKFLOW_NAME", "WORKFLOW_RUN_ID"]
)
glue_context = GlueContext(SparkContext.getOrCreate())
spark = glue_context.spark_session
spark.conf.set("spark.sql.session.timeZone", "UTC")
job = Job(glue_context)
job.init(args["JOB_NAME"], args)
glue = boto3.client("glue")
workflow_run = {"Name": args["WORKFLOW_NAME"], "RunId": args["WORKFLOW_RUN_ID"]}


def judge(checked) -> None:
    """Stop the job if a rule fails. "problem" is empty in good rows, so few may have one."""
    results = EvaluateDataQuality.apply(
        frame=DynamicFrame.fromDF(checked, glue_context, "checked"),
        ruleset=RULES,
        publishing_options={
            "dataQualityEvaluationContext": "orders",
            "enableDataQualityCloudWatchMetrics": False,
            "enableDataQualityResultsPublishing": False,
        },
    ).toDF()
    results.show(truncate=False)
    failed = [row["Rule"] for row in results.collect() if row["Outcome"] != "Passed"]
    if failed:
        glue.put_workflow_run_properties(
            **workflow_run, RunProperties={"failed_rules": "; ".join(failed)}
        )
        raise RuntimeError(f"not published, because of: {'; '.join(failed)}")


def publish(checked) -> None:
    folder = f"s3://{args['bucket']}/rejected/{args['WORKFLOW_RUN_ID']}/"
    orders.rejected(checked).coalesce(1).write.mode("overwrite").json(folder)
    # This sink also creates the table and its new partitions in the catalog, without a crawler.
    sink = glue_context.getSink(
        connection_type="s3",
        path=f"s3://{args['bucket']}/curated/orders/",
        enableUpdateCatalog=True,
        updateBehavior="UPDATE_IN_DATABASE",
        partitionKeys=["month"],
    )
    sink.setCatalogInfo(catalogDatabase=args["database"], catalogTableName="orders")
    sink.setFormat("glueparquet", compression="snappy")
    rows = orders.good(checked).coalesce(1)  # one file per month, as the data is small
    sink.writeFrame(DynamicFrame.fromDF(rows, glue_context, "good"))


if glue.get_workflow_run_properties(**workflow_run)["RunProperties"].get("rows", "0") == "0":
    print("no new rows, so there is nothing to publish")
else:
    draft = spark.read.parquet(f"s3://{args['bucket']}/draft/{args['WORKFLOW_RUN_ID']}/")
    judge(draft)
    publish(draft)
job.commit()
