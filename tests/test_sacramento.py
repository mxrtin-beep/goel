"""
Tests for the Sacramento County Coroner unidentified-persons adapter,
built around real HTML pages fetched on 2026-12-01 (saved in
tests/fixtures/sacramento/, not hand-written).
"""

from pathlib import Path

from goel.ingest.sacramento import SacramentoUnidentifiedAdapter
from goel.schema import RecordType, Sex

FIXTURES = Path(__file__).parent / "fixtures" / "sacramento"


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class _ListingAndDetailFetcher:
    def __init__(self):
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        if url.endswith("/unidentified-deceased-persons.html"):
            return _read("listing.html")
        if url.endswith("case-05-01467-unidentified-deceased-person.html"):
            return _read("detail_05-01467.html")
        if url.endswith("case-00-03975-unidentified-deceased-person.html"):
            return _read("detail_00-03975.html")
        # Any other real detail page in the listing: reuse one real fixture
        # rather than fetching all 43 for this test.
        return _read("detail_00-03975.html")


def test_adapter_parses_every_listed_case():
    fetcher = _ListingAndDetailFetcher()
    adapter = SacramentoUnidentifiedAdapter(fetcher=fetcher)
    records = adapter.load()
    assert len(records) == 43
    assert all(r.record_type == RecordType.UNIDENTIFIED for r in records)
    assert all(r.event.state == "CA" for r in records)
    assert all(r.event.county == "Sacramento County" for r in records)


def test_adapter_parses_a_fully_filled_in_case():
    fetcher = _ListingAndDetailFetcher()
    adapter = SacramentoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "05-01467"]
    assert record.physical.sex == Sex.FEMALE
    assert record.physical.race_ethnicity == "White"
    assert record.physical.age_min == 59
    assert record.physical.height_in_min == 63  # 5'3"
    assert record.physical.weight_lb_min == 115
    assert record.physical.hair_color == "Brown/Gray"
    assert record.physical.eye_color == "Blue"
    assert record.event.event_date.isoformat() == "2005-02-10"
    assert record.event.event_date_is_estimate is False
    assert "UCDMC" in record.narrative


def test_adapter_treats_unknown_fields_as_missing_not_literal_text():
    fetcher = _ListingAndDetailFetcher()
    adapter = SacramentoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "00-03975"]
    assert record.physical.age_min is None
    assert record.physical.height_in_min is None
    assert record.physical.weight_lb_min is None
    assert record.physical.hair_color is None
    assert record.physical.eye_color is None
    # Date of Death is "Unknown" here, so it falls back to Date Found and
    # is flagged as an estimate rather than treated as exact.
    assert record.event.event_date.isoformat() == "2000-09-15"
    assert record.event.event_date_is_estimate is True
    assert "clothing: Black jacket" in " ".join(record.physical.distinctive_features)


def test_adapter_does_not_refetch_the_same_detail_page_twice():
    fetcher = _ListingAndDetailFetcher()
    SacramentoUnidentifiedAdapter(fetcher=fetcher).load()
    detail_calls = [c for c in fetcher.calls if "unidentified-deceased-person.html" in c]
    assert len(detail_calls) == len(set(detail_calls)) == 43
