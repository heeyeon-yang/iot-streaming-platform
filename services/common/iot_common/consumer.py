"""At-least-once Kinesis consumer with DynamoDB checkpoints and an SQS dead-letter queue.

What this replaces: each service used to call get_shard_iterator(LATEST) on
startup and keep the position only in memory. Anything written to the stream
while a pod was restarting or crash-looping was skipped for good.

How it works now:
- Position is stored per (consumer, shard) in a DynamoDB checkpoint table after
  each batch. On startup the consumer resumes with AFTER_SEQUENCE_NUMBER, so a
  restart or redeploy costs latency, not data.
- A record whose handler keeps failing is retried with backoff, then sent to an
  SQS dead-letter queue with the error and its sequence number. One bad record
  can't block the shard, and it isn't silently dropped either.
- Throttling and transient AWS errors are retried with exponential backoff and
  jitter; an expired iterator is rebuilt from the last checkpoint.
- The shard list is refreshed periodically, so a reshard (split/merge) is picked
  up without a restart. Closed parent shards are dropped once fully read.
- SIGTERM stops the loop after the current batch and writes a final checkpoint,
  so a rolling deploy doesn't replay the batch that was in flight.

Delivery is at-least-once: if the pod dies after handling a batch but before the
checkpoint write, that batch is handled again on restart. Handlers must be
idempotent (stream-processor's PutItem is; alerting-service also keeps a
sequence-number dedup window).

Scaling note: there is no lease coordination, so run exactly one replica per
consumer name. Horizontal scaling would mean adding shard leases (what KCL does)
or moving to enhanced fan-out; at one shard it isn't needed.
"""

import json
import logging
import os
import random
import signal
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from . import observability as obs

log = logging.getLogger(__name__)

RETRYABLE_ERROR_CODES = {
    "ProvisionedThroughputExceededException",
    "ThrottlingException",
    "LimitExceededException",
    "InternalFailure",
    "ServiceUnavailable",
    "KMSThrottlingException",
}


def backoff_delay(attempt, base=0.2, cap=10.0):
    """Exponential backoff with full jitter (AWS Architecture Blog pattern)."""
    return random.uniform(0, min(cap, base * (2**attempt)))


class CheckpointStore:
    """One item per (consumer_name, shard_id) holding the last processed sequence number."""

    def __init__(self, table):
        self._table = table

    def get(self, consumer_name, shard_id):
        resp = self._table.get_item(
            Key={"consumer_name": consumer_name, "shard_id": shard_id},
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return item["sequence_number"] if item else None

    def put(self, consumer_name, shard_id, sequence_number):
        self._table.put_item(
            Item={
                "consumer_name": consumer_name,
                "shard_id": shard_id,
                "sequence_number": sequence_number,
                "updated_at": int(time.time()),
            }
        )


class KinesisConsumer:
    def __init__(
        self,
        consumer_name,
        handler,
        stream_name,
        kinesis_client,
        checkpoints,
        sqs_client=None,
        dlq_url=None,
        initial_position="TRIM_HORIZON",
        poll_interval=1.0,
        batch_limit=100,
        max_handler_attempts=3,
        shard_refresh_seconds=60,
        sleep=time.sleep,
    ):
        self.consumer_name = consumer_name
        self.handler = handler
        self.stream_name = stream_name
        self.kinesis = kinesis_client
        self.checkpoints = checkpoints
        self.sqs = sqs_client
        self.dlq_url = dlq_url
        self.initial_position = initial_position
        self.poll_interval = poll_interval
        self.batch_limit = batch_limit
        self.max_handler_attempts = max_handler_attempts
        self.shard_refresh_seconds = shard_refresh_seconds
        self._sleep = sleep
        self._iterators = {}
        self._closed_shards = set()
        self._last_refresh = 0.0
        self._stopping = False

    # ---- lifecycle -------------------------------------------------------

    def install_signal_handlers(self):
        def _stop(signum, _frame):
            log.info("signal received, finishing current batch", extra={"fields": {"signal": signum}})
            self._stopping = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

    def stop(self):
        self._stopping = True

    def run(self, max_iterations=None):
        iterations = 0
        while not self._stopping:
            obs.heartbeat()
            self._refresh_shards_if_due()
            got_any = False
            for shard_id in list(self._iterators):
                if self._stopping:
                    break
                got_any |= self._poll_shard(shard_id)
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if not got_any:
                self._sleep(self.poll_interval)
        log.info("consumer stopped cleanly", extra={"fields": {"consumer": self.consumer_name}})

    # ---- shards and iterators -------------------------------------------

    def _list_shard_ids(self):
        shard_ids, token = [], None
        while True:
            kwargs = {"NextToken": token} if token else {"StreamName": self.stream_name}
            resp = self._aws_call("ListShards", self.kinesis.list_shards, **kwargs)
            shard_ids += [s["ShardId"] for s in resp["Shards"]]
            token = resp.get("NextToken")
            if not token:
                return shard_ids

    def _refresh_shards_if_due(self):
        now = time.monotonic()
        if self._iterators and now - self._last_refresh < self.shard_refresh_seconds:
            return
        self._last_refresh = now
        for shard_id in self._list_shard_ids():
            if shard_id not in self._iterators and shard_id not in self._closed_shards:
                self._iterators[shard_id] = self._new_iterator(shard_id)
                log.info("tracking shard", extra={"fields": {"shard_id": shard_id}})

    def _new_iterator(self, shard_id):
        seq = self.checkpoints.get(self.consumer_name, shard_id)
        if seq:
            kwargs = {"ShardIteratorType": "AFTER_SEQUENCE_NUMBER", "StartingSequenceNumber": seq}
        else:
            kwargs = {"ShardIteratorType": self.initial_position}
        resp = self._aws_call(
            "GetShardIterator",
            self.kinesis.get_shard_iterator,
            StreamName=self.stream_name,
            ShardId=shard_id,
            **kwargs,
        )
        log.info(
            "iterator created",
            extra={"fields": {"shard_id": shard_id, "resume_from": seq or self.initial_position}},
        )
        return resp["ShardIterator"]

    # ---- reading ---------------------------------------------------------

    def _poll_shard(self, shard_id):
        try:
            resp = self._aws_call(
                "GetRecords",
                self.kinesis.get_records,
                ShardIterator=self._iterators[shard_id],
                Limit=self.batch_limit,
            )
        except ClientError as err:
            if err.response["Error"]["Code"] == "ExpiredIteratorException":
                obs.RETRIES_TOTAL.labels(self.consumer_name, "expired_iterator").inc()
                self._iterators[shard_id] = self._new_iterator(shard_id)
                return False
            raise

        records = resp.get("Records", [])
        obs.MILLIS_BEHIND_LATEST.labels(self.consumer_name, shard_id).set(resp.get("MillisBehindLatest", 0))

        if records:
            with obs.BATCH_SECONDS.labels(self.consumer_name).time():
                for record in records:
                    self._handle_with_retry(shard_id, record)
            self._checkpoint(shard_id, records[-1]["SequenceNumber"])

        next_iterator = resp.get("NextShardIterator")
        if next_iterator:
            self._iterators[shard_id] = next_iterator
        else:
            # Shard was closed by a reshard and fully read; children are picked up on refresh.
            log.info("shard closed", extra={"fields": {"shard_id": shard_id}})
            del self._iterators[shard_id]
            self._closed_shards.add(shard_id)
            self._last_refresh = 0.0
        return bool(records)

    def _handle_with_retry(self, shard_id, record):
        last_error = None
        for attempt in range(self.max_handler_attempts):
            try:
                result = self.handler(record)
                obs.RECORDS_TOTAL.labels(self.consumer_name, result or "ok").inc()
                return
            except Exception as err:  # handler errors are retried, then dead-lettered
                last_error = err
                obs.RETRIES_TOTAL.labels(self.consumer_name, "handler_error").inc()
                self._sleep(backoff_delay(attempt))
        self._dead_letter(shard_id, record, last_error)

    def _dead_letter(self, shard_id, record, error):
        obs.RECORDS_TOTAL.labels(self.consumer_name, "dlq").inc()
        data = record["Data"]
        payload = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        log.error(
            "record sent to DLQ",
            extra={"fields": {"shard_id": shard_id, "sequence_number": record["SequenceNumber"], "error": repr(error)}},
        )
        if not (self.sqs and self.dlq_url):
            return
        self._aws_call(
            "SendMessage",
            self.sqs.send_message,
            QueueUrl=self.dlq_url,
            MessageBody=json.dumps(
                {
                    "consumer": self.consumer_name,
                    "stream": self.stream_name,
                    "shard_id": shard_id,
                    "sequence_number": record["SequenceNumber"],
                    "partition_key": record.get("PartitionKey"),
                    "error": repr(error),
                    "data": payload,
                }
            ),
        )

    def _checkpoint(self, shard_id, sequence_number):
        self._aws_call("PutItem(checkpoint)", self.checkpoints.put, self.consumer_name, shard_id, sequence_number)
        obs.LAST_CHECKPOINT_TIMESTAMP.labels(self.consumer_name, shard_id).set(time.time())

    # ---- retries for AWS calls ------------------------------------------

    def _aws_call(self, name, fn, *args, max_attempts=6, **kwargs):
        for attempt in range(max_attempts):
            try:
                return fn(*args, **kwargs)
            except ClientError as err:
                code = err.response["Error"]["Code"]
                if code not in RETRYABLE_ERROR_CODES or attempt == max_attempts - 1:
                    raise
                obs.RETRIES_TOTAL.labels(self.consumer_name, code).inc()
                delay = backoff_delay(attempt)
                fields = {"call": name, "code": code, "delay": round(delay, 2)}
                log.warning("retrying AWS call", extra={"fields": fields})
                self._sleep(delay)


def build_from_env(consumer_name, handler, default_initial_position):
    """Wire a consumer from the ConfigMap-provided environment."""
    region = os.environ.get("AWS_REGION", "ap-northeast-2")
    cfg = Config(region_name=region, retries={"mode": "standard", "max_attempts": 3})
    kinesis = boto3.client("kinesis", config=cfg)
    table = boto3.resource("dynamodb", config=cfg).Table(os.environ["CHECKPOINT_TABLE_NAME"])

    sqs, dlq_url = None, None
    dlq_name = os.environ.get("DLQ_QUEUE_NAME")
    if dlq_name:
        sqs = boto3.client("sqs", config=cfg)
        dlq_url = sqs.get_queue_url(QueueName=dlq_name)["QueueUrl"]

    return KinesisConsumer(
        consumer_name=os.environ.get("CONSUMER_NAME", consumer_name),
        handler=handler,
        stream_name=os.environ["KINESIS_STREAM_NAME"],
        kinesis_client=kinesis,
        checkpoints=CheckpointStore(table),
        sqs_client=sqs,
        dlq_url=dlq_url,
        initial_position=os.environ.get("INITIAL_POSITION", default_initial_position),
        poll_interval=float(os.environ.get("POLL_INTERVAL_SECONDS", "1")),
    )
