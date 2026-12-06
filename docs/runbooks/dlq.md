# Runbook: records in the dead-letter queue

**Alerts:** `RecordsDeadLettered` (Prometheus), `iot-streaming-dlq-not-empty` (CloudWatch)

## What it means
A consumer retried a record 3 times with backoff and still failed, so it parked the record in SQS `iot-streaming-dlq` and moved on. The shard isn't blocked; this one record wasn't processed.

## Check
```bash
python scripts/replay-dlq.py            # lists consumer, sequence number, error, payload
```
- `SlackDeliveryError` → Slack webhook down or revoked. Check the `alerting-secrets` Secret.
- `ValidationException` / `AccessDenied` from DynamoDB → schema or IAM change.
- Anything else → a payload the handler can't deal with; reproduce with the payload in a unit test.

## Fix and replay
Once the cause is fixed:
```bash
python scripts/replay-dlq.py --replay   # re-publishes to Kinesis, deletes from the DLQ
```
Replays are safe: stream-processor's write is idempotent (same key, same item), and an extra alert is acceptable.
