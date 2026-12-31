output "stream" {
  value = aws_kinesis_stream.events.name
}

output "bucket" {
  value = aws_s3_bucket.lake.id
}

# The demo must not start before Firehose does, because Firehose skips older events.
output "firehose" {
  value = aws_kinesis_firehose_delivery_stream.lake.name
}
