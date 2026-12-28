# DataSync copies between two locations. Both are in AWS, so no agent is needed.
resource "aws_datasync_location_s3" "this" {
  for_each = {
    landing = "/partners/"
    lake    = "/from-partners/"
  }
  s3_bucket_arn = aws_s3_bucket.this[each.key].arn
  subdirectory  = each.value
  depends_on    = [aws_iam_role_policy.this, terraform_data.wait_for_roles]

  s3_config {
    bucket_access_role_arn = aws_iam_role.this[each.key].arn
  }
}

resource "aws_datasync_task" "copy" {
  name                     = "de-labs-partner-files"
  source_location_arn      = aws_datasync_location_s3.this["landing"].arn
  destination_location_arn = aws_datasync_location_s3.this["lake"].arn

  # BASIC costs $0.0125 per GB. ENHANCED costs $0.55 for every run on top of its price per GB.
  task_mode = "BASIC"

  options {
    transfer_mode          = "CHANGED"                  # skip what is the same on both sides
    preserve_deleted_files = "REMOVE"                   # a file deleted here disappears there too
    verify_mode            = "POINT_IN_TIME_CONSISTENT" # compare everything at the end
    # These belong to file systems. Between two buckets they have to be off.
    uid               = "NONE"
    gid               = "NONE"
    posix_permissions = "NONE"
  }

  # Files that are still being uploaded, by the convention we agree on with partners.
  excludes {
    filter_type = "SIMPLE_PATTERN"
    value       = "*.part"
  }
}
