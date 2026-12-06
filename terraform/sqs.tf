# Dead-letter queue for records a consumer couldn't handle after retries
# (e.g. Slack down for minutes, a payload that crashes the handler).
# The shard keeps moving, and the failed record is kept 14 days for inspection or replay.
resource "aws_sqs_queue" "dlq" {
  name                      = "${var.project_name}-dlq"
  message_retention_seconds = 1209600 # 14 days, the SQS maximum
  sqs_managed_sse_enabled   = true
}

output "dlq_url" {
  value = aws_sqs_queue.dlq.url
}
