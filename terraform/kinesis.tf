resource "aws_kinesis_stream" "sensor_data" {
  name             = "iot-sensor-data"
  shard_count      = var.kinesis_shard_count
  retention_period = 24

  # Server-side encryption with the AWS-managed key (no key to manage, no key cost).
  encryption_type = "KMS"
  kms_key_id      = "alias/aws/kinesis"

  stream_mode_details {
    stream_mode = "PROVISIONED"
  }

  # IteratorAgeMilliseconds and throughput-exceeded per shard, for the CloudWatch alarms.
  shard_level_metrics = ["IncomingRecords", "IteratorAgeMilliseconds", "WriteProvisionedThroughputExceeded"]

  tags = {
    Project = "iot-streaming"
  }
}

output "kinesis_stream_name" {
  value = aws_kinesis_stream.sensor_data.name
}

output "kinesis_stream_arn" {
  value = aws_kinesis_stream.sensor_data.arn
}
