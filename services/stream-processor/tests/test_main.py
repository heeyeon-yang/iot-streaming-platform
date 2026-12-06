import json
from decimal import Decimal

import pytest

import main


def test_to_item_converts_naming_and_uses_epoch_ms():
    item = main.to_item(
        {"deviceId": "d1", "sensorType": "temperature", "value": 21.5, "timestamp": "2026-01-01T00:00:00.250Z"},
        now=0,
    )
    assert item["device_id"] == "d1"
    assert item["sensor_type"] == "temperature"
    assert item["value"] == Decimal("21.5")  # boto3 rejects float
    assert item["timestamp"] == 1767225600250
    assert item["expires_at"] == 30 * 86400


def test_same_second_readings_get_distinct_keys():
    a = main.to_item({"deviceId": "d", "sensorType": "t", "value": 1, "timestamp": "2026-01-01T00:00:00.100Z"})
    b = main.to_item({"deviceId": "d", "sensorType": "t", "value": 2, "timestamp": "2026-01-01T00:00:00.900Z"})
    assert a["timestamp"] != b["timestamp"]


@pytest.mark.parametrize(
    "payload",
    [
        {"deviceId": "d"},
        {"deviceId": "d", "sensorType": "t", "value": 1, "timestamp": "not-a-date"},
        {"deviceId": "d", "sensorType": "t", "value": "abc", "timestamp": "2026-01-01T00:00:00Z"},
    ],
)
def test_malformed_payloads_are_rejected(payload):
    with pytest.raises(main.MalformedRecord):
        main.to_item(payload)


class FakeTable:
    def __init__(self):
        self.items = []

    def put_item(self, Item):
        self.items.append(Item)


def test_handler_writes_valid_and_skips_malformed():
    table = FakeTable()
    handle = main.make_handler(table)
    ok = {"deviceId": "d", "sensorType": "t", "value": 1, "timestamp": "2026-01-01T00:00:00Z"}
    assert handle({"SequenceNumber": "1", "Data": json.dumps(ok)}) == "ok"
    assert handle({"SequenceNumber": "2", "Data": b"{not json"}) == "malformed"
    assert len(table.items) == 1
