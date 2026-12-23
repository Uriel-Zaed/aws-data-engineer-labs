output "state_bucket" {
  description = "Bucket that holds the Terraform state of projects 02 and later."
  value       = aws_s3_bucket.state.id
}
