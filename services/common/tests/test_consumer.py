import json

import pytest
from botocore.exceptions import ClientError

from iot_common.consumer import KinesisConsumer


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "op")


class FakeCheckpoints:
    def __init__(self, initial=None):
        self.data = dict(initial or {})
        self.writes = []

    def get(self, consumer, shard):
        return self.data.get((consumer, shard))

    def put(self, consumer, shard, seq):
        self.data[(consumer, shard)] = seq
        self.writes.append((shard, seq))


class FakeKinesis:
    """One shard; records are delivered once per GetRecords call from a queue of batches."""

    def __init__(self, batches, shards=("shardId-0",), fail_first=None):
        self.batches = list(batches)
        self.shards = list(shards)
        self.iterator_requests = []
        self.fail_first = list(fail_first or [])

    def list_shards(self, **kwargs):
        return {"Shards": [{"ShardId": s} for s in self.shards]}

    def get_shard_iterator(self, **kwargs):
        self.iterator_requests.append(kwargs)
        return {"ShardIterator": f"it-{len(self.iterator_requests)}"}

    def get_records(self, **kwargs):
        if self.fail_first:
            raise client_error(self.fail_first.pop(0))
        records = self.batches.pop(0) if self.batches else []
        return {"Records": records, "NextShardIterator": "next", "MillisBehindLatest": 0}


class FakeSqs:
    def __init__(self):
        self.messages = []

    def send_message(self, QueueUrl, MessageBody):
        self.messages.append(json.loads(MessageBody))


def rec(seq, data=None):
    return {"SequenceNumber": seq, "Data": json.dumps(data or {"n": seq}).encode(), "PartitionKey": "d1"}


def make(kinesis, checkpoints=None, handler=None, sqs=None, initial="TRIM_HORIZON"):
    return KinesisConsumer(
        consumer_name="test",
        handler=handler or (lambda r: "ok"),
        stream_name="s",
        kinesis_client=kinesis,
        checkpoints=checkpoints or FakeCheckpoints(),
        sqs_client=sqs,
        dlq_url="https://sqs/dlq" if sqs else None,
        initial_position=initial,
        sleep=lambda _s: None,
    )


def test_first_start_uses_initial_position():
    kinesis = FakeKinesis([])
    make(kinesis, initial="LATEST").run(max_iterations=1)
    assert kinesis.iterator_requests[0]["ShardIteratorType"] == "LATEST"


def test_restart_resumes_after_checkpoint():
    """The core fix: a restarted consumer continues after the last processed record."""
    kinesis = FakeKinesis([])
    cps = FakeCheckpoints({("test", "shardId-0"): "42"})
    make(kinesis, cps).run(max_iterations=1)
    req = kinesis.iterator_requests[0]
    assert req["ShardIteratorType"] == "AFTER_SEQUENCE_NUMBER"
    assert req["StartingSequenceNumber"] == "42"


def test_checkpoints_last_record_of_each_batch():
    cps = FakeCheckpoints()
    seen = []
    make(FakeKinesis([[rec("1"), rec("2")], [rec("3")]]), cps, handler=lambda r: seen.append(r["SequenceNumber"])).run(
        max_iterations=2
    )
    assert seen == ["1", "2", "3"]
    assert cps.writes == [("shardId-0", "2"), ("shardId-0", "3")]


def test_poison_record_goes_to_dlq_and_shard_keeps_moving():
    sqs = FakeSqs()
    calls = []

    def handler(r):
        calls.append(r["SequenceNumber"])
        if r["SequenceNumber"] == "2":
            raise ValueError("boom")
        return "ok"

    cps = FakeCheckpoints()
    make(FakeKinesis([[rec("1"), rec("2"), rec("3")]]), cps, handler=handler, sqs=sqs).run(max_iterations=1)
    assert calls.count("2") == 3  # retried max_handler_attempts times
    assert "3" in calls  # next record still processed
    assert len(sqs.messages) == 1 and sqs.messages[0]["sequence_number"] == "2"
    assert "boom" in sqs.messages[0]["error"]
    assert cps.writes[-1] == ("shardId-0", "3")


def test_throttling_is_retried():
    kinesis = FakeKinesis([[rec("1")]], fail_first=["ProvisionedThroughputExceededException"] * 2)
    seen = []
    make(kinesis, handler=lambda r: seen.append(r["SequenceNumber"])).run(max_iterations=1)
    assert seen == ["1"]


def test_expired_iterator_is_rebuilt_from_checkpoint():
    kinesis = FakeKinesis([], fail_first=["ExpiredIteratorException"])
    cps = FakeCheckpoints({("test", "shardId-0"): "7"})
    make(kinesis, cps).run(max_iterations=1)
    assert len(kinesis.iterator_requests) == 2
    assert kinesis.iterator_requests[1]["StartingSequenceNumber"] == "7"


def test_non_retryable_error_propagates():
    kinesis = FakeKinesis([], fail_first=["AccessDeniedException"])
    with pytest.raises(ClientError):
        make(kinesis).run(max_iterations=1)


def test_stop_flag_ends_loop():
    c = make(FakeKinesis([]))
    c.stop()
    c.run()  # returns immediately instead of looping forever
