# Runbook: consumer lag / consumer not checkpointing

**Alerts:** `ConsumerFallingBehind` (Prometheus), `ConsumerNotCheckpointing` (Prometheus), `iot-streaming-kinesis-iterator-age` (CloudWatch)

## What it means
stream-processor or alerting-service is reading slower than data arrives, or has stopped. Readings still sit safely in Kinesis for 24h (retention), so nothing is lost yet, but the dashboard and alerts are delayed. Past 24h, unread records expire.

## Check
```bash
kubectl -n iot-streaming get pods -l 'app in (stream-processor,alerting-service)'
kubectl -n iot-streaming logs deploy/stream-processor --tail=50 | jq -c 'select(.level!="INFO")'
aws dynamodb scan --table-name iot-streaming-checkpoints   # last sequence number + updated_at per consumer/shard
```
Grafana "IoT Streaming Pipeline": *Consumer lag*, *Retries by reason*, *Consumer records by outcome*.

| What you see | Likely cause | Action |
|---|---|---|
| Pod CrashLoopBackOff, `AccessDenied` in logs | IRSA role / policy changed | `terraform plan` in `terraform/`, check `irsa.tf` |
| Retries `ProvisionedThroughputExceededException` | Read limit (5 reads/s/shard, 2 consumers share it) | Raise `POLL_INTERVAL_SECONDS`, or move to enhanced fan-out |
| Retries `handler_error`, DLQ rising | Downstream (DynamoDB / Slack) failing | See [dlq.md](dlq.md) |
| Pod Running, no logs, lag rising | Loop hung | Liveness probe should restart it within ~60s; if not, `kubectl rollout restart` |
| Lag high on all shards with healthy pods | Sustained load above one consumer's throughput | Add shards (`kinesis_shard_count`) — consumers pick up new shards automatically |

## After
Lag should drain on its own once the cause is fixed: the consumer resumes from its checkpoint, not from LATEST.
