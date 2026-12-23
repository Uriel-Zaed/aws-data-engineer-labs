# Orders, keyed by customer. order_key starts with the date, so a customer's orders sort by time.
resource "aws_dynamodb_table" "orders" {
  name         = "de-labs-orders"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "customer_id"
  range_key    = "order_key"

  # On-demand has no upper limit by default. This one stops a bug from running up a bill.
  on_demand_throughput {
    max_read_request_units  = 1000
    max_write_request_units = 1000
  }

  # Only key attributes are declared; every other attribute is free-form.
  attribute {
    name = "customer_id"
    type = "S"
  }
  attribute {
    name = "order_key"
    type = "S"
  }
  attribute {
    name = "total_cents"
    type = "N"
  }
  attribute {
    name = "open_status"
    type = "S"
  }

  # LSI: same partition key, other sort key. Can only be added when the table is created.
  local_secondary_index {
    name            = "by-total"
    range_key       = "total_cents"
    projection_type = "KEYS_ONLY"
  }

  # GSI: another partition key. Only open orders have open_status, so only they are in the index.
  global_secondary_index {
    name            = "open-orders"
    projection_type = "ALL"
    key_schema {
      attribute_name = "open_status"
      key_type       = "HASH"
    }
    key_schema {
      attribute_name = "order_key"
      key_type       = "RANGE"
    }
    on_demand_throughput {
      max_read_request_units  = 1000
      max_write_request_units = 1000
    }
  }

  ttl {
    enabled        = true
    attribute_name = "expires_at"
  }

  stream_enabled   = true
  stream_view_type = "NEW_AND_OLD_IMAGES"
}

# A table with almost no capacity, to show throttling.
resource "aws_dynamodb_table" "tiny" {
  name           = "de-labs-tiny"
  billing_mode   = "PROVISIONED"
  read_capacity  = 1
  write_capacity = 1
  hash_key       = "id"

  attribute {
    name = "id"
    type = "S"
  }
}
