"""Health, metrics, and structured logging for the Python workers.

One small HTTP server on :8080 serves both Kubernetes probes (/health) and
Prometheus scrapes (/metrics).

/health is a real liveness check, not a constant 200: the poll loop calls
`heartbeat()` every iteration, and if it hasn't for HEARTBEAT_TIMEOUT_SECONDS the
endpoint returns 503 so the kubelet restarts a consumer that's stuck (for
example, hung on a network call) instead of leaving it Running and doing nothing.
"""

import json
import logging
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

HEARTBEAT_TIMEOUT_SECONDS = int(os.environ.get("HEARTBEAT_TIMEOUT_SECONDS", "60"))

RECORDS_TOTAL = Counter(
    "iot_consumer_records_total",
    "Kinesis records handled, by outcome",
    ["consumer", "result"],  # result: ok | duplicate | malformed | dlq
)
BATCH_SECONDS = Histogram(
    "iot_consumer_batch_duration_seconds",
    "Time to process one GetRecords batch",
    ["consumer"],
)
MILLIS_BEHIND_LATEST = Gauge(
    "iot_consumer_millis_behind_latest",
    "How far this consumer is behind the tip of the shard (Kinesis MillisBehindLatest)",
    ["consumer", "shard_id"],
)
RETRIES_TOTAL = Counter(
    "iot_consumer_retries_total",
    "Retried AWS calls or record handlers, by reason",
    ["consumer", "reason"],
)
LAST_CHECKPOINT_TIMESTAMP = Gauge(
    "iot_consumer_last_checkpoint_timestamp_seconds",
    "Unix time of the last successful checkpoint write",
    ["consumer", "shard_id"],
)

_state = {"last_heartbeat": time.monotonic(), "fatal": False}


def heartbeat():
    _state["last_heartbeat"] = time.monotonic()


def mark_unhealthy():
    _state["fatal"] = True


def is_healthy():
    if _state["fatal"]:
        return False
    return time.monotonic() - _state["last_heartbeat"] < HEARTBEAT_TIMEOUT_SECONDS


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            ok = is_healthy()
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok" if ok else "unhealthy"}).encode())
        elif self.path == "/metrics":
            body = generate_latest()
            self.send_response(200)
            self.send_header("Content-Type", CONTENT_TYPE_LATEST)
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass  # probe and scrape traffic is noise


def start_http_server(port=8080):
    server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class _JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "fields", None)
        if extra:
            entry.update(extra)
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def setup_logging(name):
    handler = logging.StreamHandler(sys.stdout)
    if os.environ.get("LOG_FORMAT", "json") == "json":
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
    return logging.getLogger(name)
