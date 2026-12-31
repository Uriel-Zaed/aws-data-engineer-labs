# Workgroups separate teams: each has its own history, settings, permissions and limits.
resource "aws_athena_workgroup" "engineers" {
  name          = "de-labs-engineers"
  force_destroy = true # also with its query history

  configuration {
    enforce_workgroup_configuration = false # they choose where the tables they create are stored
    result_configuration {
      output_location = "s3://${aws_s3_bucket.lake.id}/results/engineers/"
    }
  }
}

resource "aws_athena_workgroup" "analysts" {
  name          = "de-labs-analysts"
  force_destroy = true

  configuration {
    enforce_workgroup_configuration = true     # nobody can override these settings
    bytes_scanned_cutoff_per_query  = 10485760 # 10 MB, the smallest limit there is
    result_configuration {
      output_location = "s3://${aws_s3_bucket.lake.id}/results/analysts/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}
