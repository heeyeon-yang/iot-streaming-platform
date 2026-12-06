#!/usr/bin/env python3
"""Inspect or replay records from the dead-letter queue.

  python scripts/replay-dlq.py              # list what's in the DLQ (doesn't delete)
  python scripts/replay-dlq.py --replay     # put each record back on the stream, then delete it

Replay re-publishes the original payload to Kinesis with the same partition key, so
it flows through the normal path again once whatever broke it is fixed.
"""

import argparse
import json

import boto3

parser = argparse.ArgumentParser()
parser.add_argument("--queue", default="iot-streaming-dlq")
parser.add_argument("--stream", default="iot-sensor-data")
parser.add_argument("--region", default="ap-northeast-2")
parser.add_argument("--replay", action="store_true")
args = parser.parse_args()

sqs = boto3.client("sqs", region_name=args.region)
kinesis = boto3.client("kinesis", region_name=args.region)
url = sqs.get_queue_url(QueueName=args.queue)["QueueUrl"]

total = 0
while True:
    msgs = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=1, VisibilityTimeout=60)
    batch = msgs.get("Messages", [])
    if not batch:
        break
    for m in batch:
        body = json.loads(m["Body"])
        total += 1
        print(f"[{body['consumer']}] seq={body['sequence_number']} error={body['error']}\n    {body['data']}")
        if args.replay:
            kinesis.put_record(
                StreamName=args.stream, Data=body["data"].encode(), PartitionKey=body.get("partition_key") or "replay"
            )
            sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
    if not args.replay:
        break  # listing only: don't keep cycling the same messages

print(f"{total} message(s) {'replayed' if args.replay else 'listed'}")
