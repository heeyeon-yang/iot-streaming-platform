import json

import pytest

import main


def record(seq, **reading):
    return {"SequenceNumber": seq, "Data": json.dumps(reading)}


def test_breach_detection():
    assert main.breach_message({"deviceId": "d", "sensorType": "temperature", "value": 85})
    assert main.breach_message({"deviceId": "d", "sensorType": "humidity", "value": 5})
    assert main.breach_message({"deviceId": "d", "sensorType": "temperature", "value": 25}) is None
    assert main.breach_message({"deviceId": "d", "sensorType": "unknown", "value": 999}) is None


def test_duplicate_sequence_numbers_alert_once():
    sent = []
    handle = main.make_handler(notify=lambda m: sent.append(m) or True)
    r = record("1", deviceId="d", sensorType="temperature", value=85)
    assert handle(r) == "ok"
    assert handle(r) == "duplicate"
    assert len(sent) == 1


def test_slack_failure_raises_so_consumer_can_retry():
    attempts = []

    def flaky(message):
        attempts.append(message)
        if len(attempts) == 1:
            raise main.SlackDeliveryError("503")
        return True

    handle = main.make_handler(notify=flaky)
    r = record("9", deviceId="d", sensorType="temperature", value=85)
    with pytest.raises(main.SlackDeliveryError):
        handle(r)
    # The retry must not be swallowed by the dedup window.
    assert handle(r) == "ok"
    assert len(attempts) == 2


def test_dedup_window_evicts_oldest():
    d = main.Deduplicator(size=2)
    assert not d.seen("a")
    assert not d.seen("b")
    assert not d.seen("c")  # evicts "a"
    assert not d.seen("a")
    assert d.seen("c")
