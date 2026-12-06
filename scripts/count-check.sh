#!/usr/bin/env bash
# Data-loss check for failure tests: send N readings for a fresh device id,
# then count what landed in DynamoDB. Sent == stored means nothing was lost.
#
#   kubectl port-forward -n iot-streaming svc/ingestion-api 3000:80 &
#   ./scripts/count-check.sh 500            # while killing pods in another terminal
set -euo pipefail
N=${1:-200}
URL=${BASE_URL:-http://localhost:3000}
DEVICE="losscheck-$(date +%s)"

ok=0
for i in $(seq 1 "$N"); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$URL/ingest" -H 'Content-Type: application/json' \
    -d "{\"deviceId\":\"$DEVICE\",\"sensorType\":\"temperature\",\"value\":20,\"timestamp\":\"$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)\"}")
  [ "$code" = 202 ] && ok=$((ok + 1))
  sleep 0.05
done
echo "accepted by API: $ok / $N (device $DEVICE)"
echo "waiting 30s for consumers to catch up..."
sleep 30
stored=$(aws dynamodb query --table-name sensor-readings \
  --key-condition-expression 'device_id = :d' \
  --expression-attribute-values "{\":d\":{\"S\":\"$DEVICE\"}}" \
  --select COUNT --query Count --output text)
echo "stored in DynamoDB:  $stored"
[ "$stored" = "$ok" ] && echo "RESULT: no data loss" || { echo "RESULT: MISMATCH"; exit 1; }
