import json

import pytest

from goel.ingest.open_feed import OpenFeedAdapter, _dig
from goel.schema import RecordType


class _StubFetcher:
    """Stands in for PoliteFetcher so these tests exercise field-mapping
    logic only, not HTTP/robots/rate-limit mechanics (see test_fetch.py)."""

    def __init__(self, body: bytes):
        self.body = body
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        return self.body


def test_dig_nested_lookup():
    obj = {"a": {"b": {"c": 5}}}
    assert _dig(obj, "a.b.c") == 5
    assert _dig(obj, "a.b.missing") is None
    assert _dig(obj, "a.x.y") is None


def test_field_map_builds_records():
    payload = [
        {"id": "UP1", "gender": "male", "loc": {"state": "TX"}},
        {"id": "UP2", "gender": "female", "loc": {"state": "OH"}},
    ]
    fetcher = _StubFetcher(json.dumps(payload).encode())
    adapter = OpenFeedAdapter(
        source_name="testfeed",
        url="https://example.com/data.json",
        record_type=RecordType.UNIDENTIFIED,
        field_map={"case_id": "id", "sex": "gender", "state": "loc.state"},
        fetcher=fetcher,
    )
    records = adapter.load()
    assert len(records) == 2
    assert records[0].source == "testfeed"
    assert records[0].source_case_id == "UP1"
    assert records[0].physical.sex.value == "male"
    assert records[0].event.state == "TX"
    assert fetcher.calls == ["https://example.com/data.json"]


def test_list_path_unwraps_nested_array():
    payload = {"results": [{"id": "UP1", "gender": "male"}]}
    fetcher = _StubFetcher(json.dumps(payload).encode())
    adapter = OpenFeedAdapter(
        source_name="testfeed",
        url="https://example.com/data.json",
        record_type=RecordType.UNIDENTIFIED,
        field_map={"case_id": "id", "sex": "gender"},
        fetcher=fetcher,
        list_path="results",
    )
    assert len(adapter.load()) == 1


def test_constants_applied_to_every_record():
    payload = [{"id": "UP1"}]
    fetcher = _StubFetcher(json.dumps(payload).encode())
    adapter = OpenFeedAdapter(
        source_name="testfeed",
        url="https://example.com/data.json",
        record_type=RecordType.UNIDENTIFIED,
        field_map={"case_id": "id"},
        fetcher=fetcher,
        constants={"state": "TX"},
    )
    [record] = adapter.load()
    assert record.event.state == "TX"


def test_non_list_at_list_path_raises_value_error():
    payload = {"results": {"not": "a list"}}
    fetcher = _StubFetcher(json.dumps(payload).encode())
    adapter = OpenFeedAdapter(
        source_name="testfeed",
        url="https://example.com/data.json",
        record_type=RecordType.UNIDENTIFIED,
        field_map={"case_id": "id"},
        fetcher=fetcher,
        list_path="results",
    )
    with pytest.raises(ValueError):
        adapter.load()


def test_field_map_without_case_id_rejected_at_construction():
    with pytest.raises(ValueError):
        OpenFeedAdapter(
            source_name="testfeed",
            url="https://example.com/data.json",
            record_type=RecordType.UNIDENTIFIED,
            field_map={"sex": "gender"},
            fetcher=_StubFetcher(b"[]"),
        )
