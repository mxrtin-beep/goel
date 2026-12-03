"""
Tests for the San Mateo County Coroner unidentified-persons adapter,
built around real HTML pages fetched on 2026-12-03 (saved in
tests/fixtures/san_mateo/, not hand-written).
"""

from pathlib import Path

from goel.ingest.san_mateo import LISTING_URLS, SanMateoUnidentifiedAdapter, _DETAIL_LINK_PATTERN, _parse_age
from goel.schema import RecordType, Sex

FIXTURES = Path(__file__).parent / "fixtures" / "san_mateo"


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_detail_link_pattern_excludes_the_bare_category_links():
    john_html = _read("listing_john_doe.html").decode()
    jane_html = _read("listing_jane_doe.html").decode()
    john_paths = {m.group(1) for m in _DETAIL_LINK_PATTERN.finditer(john_html)}
    jane_paths = {m.group(1) for m in _DETAIL_LINK_PATTERN.finditer(jane_html)}
    assert "/coroner/john-doe" not in john_paths
    assert "/coroner/jane-doe" not in jane_paths
    assert len(john_paths) == 22
    assert len(jane_paths) == 3


def test_parse_age_handles_the_real_formats_seen():
    assert _parse_age("Adult") == (None, None)  # a life-stage label, not a number
    assert _parse_age("Approximately 33-42 years") == (33, 42)
    assert _parse_age("25-45 years old") == (25, 45)
    assert _parse_age("Unknown") == (None, None)


class _ListingAndDetailFetcher:
    def __init__(self):
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        if url == LISTING_URLS["john-doe"]:
            return _read("listing_john_doe.html")
        if url == LISTING_URLS["jane-doe"]:
            return _read("listing_jane_doe.html")
        if url.endswith("/john-doe-77-398"):
            return _read("detail_john-doe-77-398.html")
        if url.endswith("/john-doe-00-22-case-00-2021"):
            return _read("detail_john-doe-00-22-case-00-2021.html")
        if url.endswith("/jane-doe-02-94-case-94-0396"):
            return _read("detail_jane-doe-02-94-case-94-0396.html")
        if url.endswith("/john-doe-23-case-81-1015"):
            return _read("detail_john-doe-23-case-81-1015.html")
        if url.endswith("/john-doe-78-03-78-1139"):
            return _read("detail_john-doe-78-03-78-1139.html")
        if url.endswith("/jane-doe-13-01-13-00116"):
            return _read("detail_jane-doe-13-01-13-00116.html")
        # Any other real detail page on the listing: reuse one real
        # fixture rather than fetching all 25 for this test.
        return _read("detail_john-doe-77-398.html")


def test_adapter_parses_every_listed_case():
    fetcher = _ListingAndDetailFetcher()
    adapter = SanMateoUnidentifiedAdapter(fetcher=fetcher)
    records = adapter.load()
    assert len(records) == 25
    assert all(r.record_type == RecordType.UNIDENTIFIED for r in records)
    assert all(r.event.state == "CA" for r in records)
    assert all(r.event.county == "San Mateo County" for r in records)


def test_adapter_parses_a_case_using_the_description_of_remains_header():
    """john-doe-77-398 uses "Gender:" (not "Sex:") and has several
    "Unknown" fields that must come through as None."""
    fetcher = _ListingAndDetailFetcher()
    adapter = SanMateoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "john-doe-77-398"]
    assert record.physical.sex == Sex.MALE
    assert record.physical.height_in_min is None
    assert record.physical.weight_lb_min == 170
    assert record.physical.race_ethnicity == "European descent"
    assert record.physical.hair_color is None
    assert record.event.event_date.isoformat() == "1977-04-27"
    assert record.event.event_date_is_estimate is True


def test_adapter_parses_feet_inches_height_and_an_age_range():
    """john-doe-00-22-case-00-2021 uses "Sex:" (not "Gender:") and
    "Approximately 5' 8"" for height — the "Approximately" qualifier
    must be stripped before feet-inches parsing."""
    fetcher = _ListingAndDetailFetcher()
    adapter = SanMateoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "john-doe-00-22-case-00-2021"]
    assert record.physical.sex == Sex.MALE
    assert record.physical.height_in_min == 68
    assert record.physical.age_min == 33
    assert record.physical.age_max == 42
    assert record.physical.weight_lb_min is None  # "Undetermined"
    assert any("clothing:" in f for f in record.physical.distinctive_features)


def test_adapter_parses_the_forensic_anthropological_survey_header_variant():
    """jane-doe-02-94-case-94-0396 uses the other real header
    ("Notable Characteristics Based Upon a Forensic Anthropological
    Survey:") instead of "Description of Remains:"."""
    fetcher = _ListingAndDetailFetcher()
    adapter = SanMateoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "jane-doe-02-94-case-94-0396"]
    assert record.physical.sex == Sex.FEMALE
    assert record.physical.age_min == 25
    assert record.physical.age_max == 45
    assert record.event.event_date.isoformat() == "1994-03-01"


def test_adapter_converts_a_newborn_case_given_in_grams_not_pounds():
    """Regression for a real bug found via a live run on 2026-12-03:
    john-doe-23-case-81-1015 is a newborn whose weight is given as
    "3350 grams", not pounds — taking the digits at face value gave a
    physically impossible 3350lb weight. Also covers that case's height
    ("21 inches", no feet mark at all, unlike every other case)."""
    fetcher = _ListingAndDetailFetcher()
    adapter = SanMateoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "john-doe-23-case-81-1015"]
    assert record.physical.weight_lb_min == 7
    assert record.physical.height_in_min == 21


def test_adapter_does_not_let_an_unlisted_sub_field_swallow_the_sex():
    """Regression for a real bug found via a live run on 2026-12-03:
    john-doe-78-03-78-1139 has "Gender: Male LKA: Dead ~2 years Age:
    Adult, 27-32 years..." — "LKA:" (not in this adapter's label list)
    wasn't recognized as a field boundary, so the sex value became
    "Male LKA: Dead ~2 years", which failed to normalize to anything at
    all and silently came through as Sex.UNKNOWN."""
    fetcher = _ListingAndDetailFetcher()
    adapter = SanMateoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "john-doe-78-03-78-1139"]
    assert record.physical.sex == Sex.MALE
    assert record.physical.age_min == 27
    assert record.physical.age_max == 32


def test_adapter_finds_fields_with_no_preceding_header_phrase():
    """Regression for a real bug found via a live run on 2026-12-03:
    jane-doe-13-01-13-00116 has no "Description of Remains:" or
    "Notable Characteristics..." header at all — the labeled fields
    just follow the narrative directly — so anchoring content-start on
    either header phrase missed this page entirely and every field came
    through as None."""
    fetcher = _ListingAndDetailFetcher()
    adapter = SanMateoUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "jane-doe-13-01-13-00116"]
    assert record.physical.sex == Sex.FEMALE
    assert record.physical.age_min == 33
    assert record.physical.age_max == 46


def test_adapter_does_not_refetch_the_same_detail_page_twice():
    fetcher = _ListingAndDetailFetcher()
    SanMateoUnidentifiedAdapter(fetcher=fetcher).load()
    detail_calls = [c for c in fetcher.calls if "/coroner/" in c and c not in LISTING_URLS.values()]
    assert len(detail_calls) == len(set(detail_calls)) == 25
