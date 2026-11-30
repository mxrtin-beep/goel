"""
Tests for the Oregon Missing Persons adapter, built around two real rows
fetched from data.oregon.gov on 2026-11-30 — see
goel/ingest/oregon.py's module docstring.
"""

import json

from goel.ingest.oregon import OregonMissingPersonsAdapter, _derive_case_id, _parse_age_span, _parse_event_date
from goel.schema import RecordType, Sex

REAL_SAMPLE = [
    {
        "name": "AAMOTH TIM LEON",
        "county": "MULTNOMAH       ",
        "date_last_contact": "01/01/1970",
        "date_last_contact_age": "21",
        "current_age": "76",
        "sex": "M",
        "race": "WHITE",
        "hair": "BLOND OR STRAWBERRY",
        "eye": "BLUE",
        "height": "5' 11''",
        "weight": "160",
        "agencyname": "MULTNOMAH COUNTY SHERIFFS OFFICE",
    },
    {
        "name": "ABUSAYAD MOHAMMAD ",
        "county": "MULTNOMAH       ",
        "date_last_contact": "09/30/2024",
        "date_last_contact_age": "12",
        "current_age": "13",
        "sex": "M",
        "race": "BLACK",
        "hair": "BLACK",
        "eye": "BROWN",
        "height": "5' 4''",
        "weight": "150",
        "agencyname": "GRESHAM POLICE DEPARTMENT",
    },
]


class _StubFetcher:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()

    def get(self, url):
        return self.body


def test_parse_age_span_uses_min_and_max_of_both_ages():
    assert _parse_age_span("76", "21") == (21, 76)
    assert _parse_age_span("13", "12") == (12, 13)
    assert _parse_age_span(None, "21") == (21, 21)
    assert _parse_age_span(None, None) == (None, None)


def test_parse_event_date_treats_epoch_sentinel_as_unknown():
    assert _parse_event_date("01/01/1970") is None
    assert _parse_event_date("09/30/2024") == "2024-09-30"
    assert _parse_event_date(None) is None


def test_derive_case_id_is_stable_and_distinct():
    id1 = _derive_case_id(REAL_SAMPLE[0])
    id2 = _derive_case_id(REAL_SAMPLE[1])
    assert id1 != id2
    assert id1 == _derive_case_id(REAL_SAMPLE[0])  # same row -> same id, every time
    assert id1.startswith("OR-")


def test_adapter_builds_correct_records_from_real_sample():
    adapter = OregonMissingPersonsAdapter(fetcher=_StubFetcher(REAL_SAMPLE))
    records = adapter.load()
    assert len(records) == 2

    r1 = next(r for r in records if r.name == "AAMOTH TIM LEON")
    assert r1.record_type == RecordType.MISSING
    assert r1.physical.sex == Sex.MALE
    assert r1.physical.age_min == 21
    assert r1.physical.age_max == 76
    assert r1.physical.height_in_min == 71
    assert r1.physical.height_in_max == 71
    assert r1.physical.weight_lb_min == 160
    assert r1.physical.race_ethnicity == "WHITE"
    assert r1.event.event_date is None  # the 1970 sentinel, not a real date
    assert r1.event.state == "OR"
    assert r1.event.county == "MULTNOMAH"  # trimmed
    assert "MULTNOMAH COUNTY SHERIFFS OFFICE" in r1.narrative

    r2 = next(r for r in records if r.name == "ABUSAYAD MOHAMMAD")  # trimmed
    assert r2.physical.age_min == 12
    assert r2.physical.age_max == 13
    assert r2.physical.height_in_min == 64
    assert r2.event.event_date.isoformat() == "2024-09-30"


def test_adapter_handles_missing_optional_fields_gracefully():
    minimal = [{"name": "TEST PERSON", "county": "TEST"}]
    adapter = OregonMissingPersonsAdapter(fetcher=_StubFetcher(minimal))
    [record] = adapter.load()
    assert record.name == "TEST PERSON"
    assert record.physical.sex == Sex.UNKNOWN
    assert record.physical.age_min is None
    assert record.physical.weight_lb_min is None
