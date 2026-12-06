"""alerting-service: Kinesis -> threshold check -> Slack.

The read loop (checkpoints, retries, DLQ, graceful shutdown) is in
iot_common.consumer; this file only decides whether a reading needs an alert.
"""

import json
import os
import urllib.error
import urllib.request
from collections import deque

from prometheus_client import Counter

from iot_common import observability as obs
from iot_common.consumer import build_from_env

log = obs.setup_logging("alerting-service")

SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL", "")

# Threshold per sensor type. Anything outside [min, max] triggers an alert.
# Overridable with THRESHOLDS_JSON so ops can tune it from the ConfigMap without a rebuild.
DEFAULT_THRESHOLDS = {
    "temperature": {"min": 0, "max": 40},
    "humidity": {"min": 10, "max": 90},
}
THRESHOLDS = json.loads(os.environ["THRESHOLDS_JSON"]) if os.environ.get("THRESHOLDS_JSON") else DEFAULT_THRESHOLDS

ALERTS_TOTAL = Counter("iot_alerts_total", "Threshold alerts raised", ["sensor_type", "delivered"])


class SlackDeliveryError(Exception):
    pass


class Deduplicator:
    """Remember the last N sequence numbers.

    Checkpoints make delivery at-least-once: if the pod dies after alerting but
    before the checkpoint write, the batch is replayed. This window drops those
    replays within a process; across a crash a repeat alert is possible and
    accepted (an extra alert is better than a missed one).
    """

    def __init__(self, size=500):
        self._order = deque(maxlen=size)
        self._seen = set()

    def seen(self, key):
        if key in self._seen:
            return True
        if len(self._order) == self._order.maxlen:
            self._seen.discard(self._order[0])
        self._order.append(key)
        self._seen.add(key)
        return False

    def forget(self, key):
        self._seen.discard(key)


def breach_message(reading, thresholds=None):
    """Return the alert text if the reading is out of range, else None."""
    thresholds = thresholds or THRESHOLDS
    limits = thresholds.get(reading.get("sensorType"))
    value = reading.get("value")
    if limits is None or not isinstance(value, (int, float)):
        return None
    if limits["min"] <= value <= limits["max"]:
        return None
    return (
        f":warning: {reading['deviceId']} reported {reading['sensorType']}={value}, "
        f"outside expected range [{limits['min']}, {limits['max']}]"
    )


def send_slack(message):
    if not SLACK_WEBHOOK_URL:
        log.info("no webhook configured, alert logged only", extra={"fields": {"alert": message}})
        return False
    request = urllib.request.Request(
        SLACK_WEBHOOK_URL,
        data=json.dumps({"text": message}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(request, timeout=5)
        return True
    except (urllib.error.URLError, TimeoutError) as err:
        # Raise so the consumer retries with backoff, then dead-letters it.
        # Previously this was printed and swallowed, so a Slack outage lost alerts silently.
        raise SlackDeliveryError(str(err)) from err


def make_handler(dedup=None, notify=send_slack):
    dedup = dedup or Deduplicator()

    def handle(record):
        if dedup.seen(record["SequenceNumber"]):
            return "duplicate"
        try:
            reading = json.loads(record["Data"])
        except json.JSONDecodeError:
            return "malformed"
        if not all(k in reading for k in ("deviceId", "sensorType", "value")):
            return "malformed"
        message = breach_message(reading)
        if message:
            log.warning("threshold breached", extra={"fields": {"device_id": reading["deviceId"], "alert": message}})
            try:
                delivered = notify(message)
            except SlackDeliveryError:
                dedup.forget(record["SequenceNumber"])  # let the retry through
                raise
            ALERTS_TOTAL.labels(reading["sensorType"], str(bool(delivered)).lower()).inc()
        return "ok"

    return handle


def main():
    obs.start_http_server(port=8080)
    # LATEST on first start: alerting on readings from up to 24h ago isn't useful.
    # After that the checkpoint takes over, so restarts don't skip anything.
    consumer = build_from_env("alerting-service", make_handler(), default_initial_position="LATEST")
    consumer.install_signal_handlers()
    log.info("alerting-service started", extra={"fields": {"thresholds": THRESHOLDS}})
    try:
        consumer.run()
    except Exception:
        log.exception("fatal error in consumer loop")
        obs.mark_unhealthy()
        raise


if __name__ == "__main__":
    main()
