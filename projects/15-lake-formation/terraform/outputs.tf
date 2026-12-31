output "bucket" {
  value = aws_s3_bucket.lake.id
}

output "database" {
  value = aws_glue_catalog_database.shop.name
}

output "region_of_analyst" {
  value = var.region_of_analyst
}

output "tag" {
  value = aws_lakeformation_lf_tag.sensitivity.key
}

output "analysts" {
  value = {
    for name in local.analysts : name => {
      role      = aws_iam_role.analyst[name].arn
      workgroup = aws_athena_workgroup.analyst[name].name
    }
  }
}
