"""
Tests for the Cook County Unidentified Persons adapter, built around the
real response the repo owner pasted from a browser on 2026-11-30 (not a
guessed shape) — see goel/ingest/cook_county.py's module docstring.
"""

import json

from goel.ingest.cook_county import (
    CookCountyUnidentifiedAdapter,
    _parse_description_blob,
    _parse_feet_inches,
    _parse_height_range,
    _parse_int_range,
    _parse_weight,
    _split_clothing,
)
from goel.schema import RecordType, Sex

REAL_SAMPLE = [
    {
        "case_number": "ME2026-04554",
        "date_found": "2026-08-25T00:00:00.000",
        "sex": "Male",
        "race": "Hisapnic or Asian",
        "age_range": "45-60",
        "location_details": (
            "Skeletonized remains found in an overgrown abandoned lot "
            "that used to be storage units"
        ),
        "description": (
            "Hair: Brown           Weight: n/a         Height: 5'4-6'0"
            "                                                      "
            "Property: cell phone, cell phone charger, two lighters."
        ),
        "clothing": (
            "Leather black jacket, brand: IZOD. Black zipper hoodie sweater, "
            "brand:32 HEAT, size: XL. Black parka coat, brand:Timberland, "
            "size:L/G. Black gym shoes, brand:Nike, size: 11"
        ),
        "property": "Cell phone, cell phone charger, two lighters.",
    }
]


class _StubFetcher:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        return self.body


def test_parse_int_range():
    assert _parse_int_range("45-60") == (45, 60)
    assert _parse_int_range("50") == (50, 50)
    assert _parse_int_range(None) == (None, None)
    assert _parse_int_range("") == (None, None)
    assert _parse_int_range("not-a-number") == (None, None)


def test_parse_feet_inches():
    assert _parse_feet_inches("5'4") == 64
    assert _parse_feet_inches("6'0") == 72
    assert _parse_feet_inches(None) is None
    assert _parse_feet_inches("n/a") is None


def test_parse_height_range():
    assert _parse_height_range("5'4-6'0") == (64, 72)
    assert _parse_height_range("n/a") == (None, None)
    assert _parse_height_range("") == (None, None)
    assert _parse_height_range("5'9") == (69, 69)


def test_parse_weight():
    assert _parse_weight("n/a") is None
    assert _parse_weight(None) is None
    assert _parse_weight("150") == 150
    assert _parse_weight("150 lbs") == 150


def test_parse_description_blob_matches_real_sample():
    text = REAL_SAMPLE[0]["description"]
    parsed = _parse_description_blob(text)
    assert parsed == {
        "hair": "Brown",
        "weight": "n/a",
        "height": "5'4-6'0",
        "property": "cell phone, cell phone charger, two lighters.",
    }


def test_split_clothing():
    items = _split_clothing(REAL_SAMPLE[0]["clothing"])
    assert items == [
        "Leather black jacket, brand: IZOD",
        "Black zipper hoodie sweater, brand:32 HEAT, size: XL",
        "Black parka coat, brand:Timberland, size:L/G",
        "Black gym shoes, brand:Nike, size: 11",
    ]


def test_adapter_builds_correct_record_from_real_sample():
    adapter = CookCountyUnidentifiedAdapter(fetcher=_StubFetcher(REAL_SAMPLE))
    [record] = adapter.load()

    assert record.source == "cook_county_me_unidentified"
    assert record.source_case_id == "ME2026-04554"
    assert record.record_type == RecordType.UNIDENTIFIED
    assert record.physical.sex == Sex.MALE
    assert record.physical.age_min == 45
    assert record.physical.age_max == 60
    assert record.physical.height_in_min == 64
    assert record.physical.height_in_max == 72
    assert record.physical.weight_lb_min is None  # "n/a" in the real sample
    assert record.physical.weight_lb_max is None
    assert record.physical.race_ethnicity == "Hisapnic or Asian"  # source's own typo, kept as-is
    assert record.physical.hair_color == "Brown"
    assert "property: Cell phone, cell phone charger, two lighters." in record.physical.distinctive_features
    assert any("IZOD" in f for f in record.physical.distinctive_features)
    assert record.event.event_date.isoformat() == "2026-08-25"
    assert record.event.state == "IL"
    assert record.event.county == "Cook"
    assert "Skeletonized remains" in record.narrative


def test_adapter_handles_missing_optional_fields_gracefully():
    minimal = [{"case_number": "ME2026-0001"}]
    adapter = CookCountyUnidentifiedAdapter(fetcher=_StubFetcher(minimal))
    [record] = adapter.load()
    assert record.source_case_id == "ME2026-0001"
    assert record.physical.sex == Sex.UNKNOWN
    assert record.physical.age_min is None
    assert record.physical.distinctive_features == []


def test_normalize_sex_handles_real_world_abbreviations():
    from goel.ingest.cook_county import _normalize_sex

    assert _normalize_sex("Male") == "male"
    assert _normalize_sex("F") == "female"
    assert _normalize_sex("Unk") == "unknown"  # the real value that first broke this
    assert _normalize_sex(None) == "unknown"
    assert _normalize_sex("") == "unknown"


def test_one_bad_record_is_skipped_not_fatal_to_the_whole_batch():
    batch = [
        {"case_number": "ME2026-GOOD", "sex": "Male"},
        {"sex": "Male"},  # missing case_number entirely -> KeyError inside _to_record
        {"case_number": "ME2026-GOOD-2", "sex": "Female"},
    ]
    adapter = CookCountyUnidentifiedAdapter(fetcher=_StubFetcher(batch))
    records = adapter.load()
    assert {r.source_case_id for r in records} == {"ME2026-GOOD", "ME2026-GOOD-2"}
