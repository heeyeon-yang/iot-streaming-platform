resource "aws_dynamodb_table" "sensor_readings" {
  name         = "sensor-readings"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "device_id"
  range_key    = "timestamp" # epoch milliseconds

  attribute {
    name = "device_id"
    type = "S"
  }

  attribute {
    name = "timestamp"
    type = "N"
  }

  # Old readings expire on their own instead of growing storage cost forever.
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  tags = {
    Project = "iot-streaming"
  }
}

# Kinesis consumer checkpoints: one item per (consumer, shard) with the last processed
# sequence number. Lets stream-processor and alerting-service resume after a restart
# instead of jumping to LATEST and skipping what arrived in between.
resource "aws_dynamodb_table" "checkpoints" {
  name         = "${var.project_name}-checkpoints"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "consumer_name"
  range_key    = "shard_id"

  attribute {
    name = "consumer_name"
    type = "S"
  }

  attribute {
    name = "shard_id"
    type = "S"
  }
}

output "dynamodb_table_name" {
  value = aws_dynamodb_table.sensor_readings.name
}

output "checkpoint_table_name" {
  value = aws_dynamodb_table.checkpoints.name
}
