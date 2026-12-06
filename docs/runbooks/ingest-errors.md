# Runbook: ingest error rate high

**Alert:** `IngestErrorRateHigh` — more than 5% of `/ingest` requests returned 502 for 5 minutes.

## What it means
ingestion-api is up but can't write to Kinesis. Devices get 502 and must retry; readings that aren't retried are lost.

## Check
```bash
kubectl -n iot-streaming logs deploy/ingestion-api --tail=100 | jq -c 'select(.level=="ERROR") | .error' | sort | uniq -c
```
| `error` | Cause | Action |
|---|---|---|
| `ProvisionedThroughputExceededException` | Over 1,000 records/s or 1 MB/s per shard (also CloudWatch `kinesis-write-throttled`) | Increase `kinesis_shard_count` and apply; devices should batch via `/ingest/batch` |
| `AccessDeniedException` | IRSA role trust / policy | Check ServiceAccount annotation vs `terraform output irsa_role_arns` |
| `ResourceNotFoundException` | Stream doesn't exist (destroyed, renamed) | Check `KINESIS_STREAM_NAME` in the ConfigMap |
| timeouts / `ENOTFOUND` | NAT gateway or DNS | Check NetworkPolicy egress (443, DNS) and NAT gateway health |
