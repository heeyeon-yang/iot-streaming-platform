"""stream-processor: Kinesis -> DynamoDB.

The read loop (checkpoints, retries, DLQ, graceful shutdown) is in
iot_common.consumer; this file only knows how to turn one record into one item.
"""

import json
import os
import time
from datetime import datetime
from decimal import Decimal

import boto3

from iot_common import observability as obs
from iot_common.consumer import build_from_env

log = obs.setup_logging("stream-processor")

READING_TTL_DAYS = int(os.environ.get("READING_TTL_DAYS", "30"))
REQUIRED_FIELDS = ("deviceId", "sensorType", "value", "timestamp")


class MalformedRecord(Exception):
    """Payload can't ever be stored; retrying won't help, so it goes straight to 'malformed'."""


def to_item(payload, now=None):
    """Translate the ingestion-api payload into the DynamoDB item shape.

    Incoming payload uses camelCase keys (deviceId, sensorType) and an ISO 8601
    timestamp string, produced by the Node.js ingestion-api. The table uses
    snake_case keys with a numeric range key, so we convert here.

    The range key is epoch *milliseconds*. With epoch seconds, two readings from
    the same device in the same second had the same key and the second PutItem
    silently overwrote the first. Milliseconds keep them distinct, and because the
    key is derived from the payload, replaying the same record writes the same
    item again: PutItem is idempotent, which at-least-once delivery requires.
    """
    if not all(field in payload for field in REQUIRED_FIELDS):
        raise MalformedRecord(f"missing fields: {payload}")
    try:
        ts = datetime.fromisoformat(str(payload["timestamp"]).replace("Z", "+00:00"))
        value = Decimal(str(payload["value"]))
    except (ValueError, ArithmeticError) as err:
        raise MalformedRecord(str(err)) from err

    now = now if now is not None else time.time()
    return {
        "device_id": str(payload["deviceId"]),
        "sensor_type": str(payload["sensorType"]),
        "value": value,
        "timestamp": int(ts.timestamp() * 1000),
        "expires_at": int(now) + READING_TTL_DAYS * 86400,
    }


def make_handler(table):
    def handle(record):
        try:
            payload = json.loads(record["Data"])
            item = to_item(payload)
        except (MalformedRecord, json.JSONDecodeError) as err:
            fields = {"error": str(err), "sequence_number": record["SequenceNumber"]}
            log.warning("skipping malformed record", extra={"fields": fields})
            return "malformed"
        table.put_item(Item=item)
        return "ok"

    return handle


def main():
    obs.start_http_server(port=8080)
    table = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "ap-northeast-2")).Table(
        os.environ.get("DYNAMODB_TABLE_NAME", "sensor-readings")
    )
    # TRIM_HORIZON on first start: nothing in the stream's retention window is skipped.
    consumer = build_from_env("stream-processor", make_handler(table), default_initial_position="TRIM_HORIZON")
    consumer.install_signal_handlers()
    log.info("stream-processor started")
    try:
        consumer.run()
    except Exception:
        log.exception("fatal error in consumer loop")
        obs.mark_unhealthy()
        raise


if __name__ == "__main__":
    main()
