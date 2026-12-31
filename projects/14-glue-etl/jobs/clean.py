"""Glue job 1: read the order files that are new, check every row, and store the result as a draft.

The bookmark remembers which files were read. It moves on only at job.commit(), so if anything
fails before that, the next run reads the same files again.
"""

import sys

import boto3
import orders
from awsglue.context import GlueContext
from awsglue.job import Job
from awsglue.utils import getResolvedOptions
from pyspark.context import SparkContext

args = getResolvedOptions(sys.argv, ["JOB_NAME", "bucket", "WORKFLOW_NAME", "WORKFLOW_RUN_ID"])
glue_context = GlueContext(SparkContext.getOrCreate())
spark = glue_context.spark_session
spark.conf.set("spark.sql.session.timeZone", "UTC")
job = Job(glue_context)
job.init(args["JOB_NAME"], args)

# A DynamicFrame needs no schema. If a column holds numbers in one row and text in another, it
# keeps both, as a "choice". transformation_ctx is the name the bookmark is stored under.
frame = glue_context.create_dynamic_frame.from_options(
    connection_type="s3",
    connection_options={"paths": [f"s3://{args['bucket']}/raw/orders/"], "recurse": True},
    format="json",
    transformation_ctx="raw_orders",
)
rows = frame.count()
print(f"{rows} new rows")
if rows:
    frame.printSchema()
    # Settle every choice as text. orders.check() converts the text to the right types.
    raw = frame.resolveChoice(choice="cast:string").toDF()
    draft = f"s3://{args['bucket']}/draft/{args['WORKFLOW_RUN_ID']}/"
    orders.check(raw).write.mode("overwrite").parquet(draft)

# Jobs of one workflow run can leave notes for each other.
boto3.client("glue").put_workflow_run_properties(
    Name=args["WORKFLOW_NAME"], RunId=args["WORKFLOW_RUN_ID"], RunProperties={"rows": str(rows)}
)
job.commit()
