"""
Tests for the Orange County Sheriff-Coroner unidentified-persons adapter,
built around real HTML pages fetched on 2026-12-02 (saved in
tests/fixtures/orange_county/, not hand-written).
"""

from pathlib import Path

from goel.ingest.orange_county import (
    LISTING_URLS,
    OrangeCountyUnidentifiedAdapter,
    _DETAIL_LINK_PATTERN,
    _parse_oc_date,
)
from goel.schema import RecordType, Sex

FIXTURES = Path(__file__).parent / "fixtures" / "orange_county"


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_detail_link_pattern_finds_real_case_links_on_both_listings():
    john_html = _read("listing_john_does.html").decode()
    jane_html = _read("listing_jane_does.html").decode()
    john_paths = {m.group(1) for m in _DETAIL_LINK_PATTERN.finditer(john_html)}
    jane_paths = {m.group(1) for m in _DETAIL_LINK_PATTERN.finditer(jane_html)}
    # The real listings link to many more URLs than there are real cases
    # (old vs current path prefix, "/john-does/NN" vs "/john-does-NN" —
    # see the module docstring) — this just confirms the link pattern
    # finds a realistic number of them and doesn't accidentally match the
    # bare "/john-does" / "/jane-does" category links themselves.
    assert len(john_paths) > 40
    assert len(jane_paths) > 30
    # The John Does listing's nav also links to the Jane Does page (and
    # vice versa) — harmless, since load() dedupes by path across both
    # listings — so this only checks the bare category links themselves
    # (no case suffix at all) are excluded, not that the two sets are
    # disjoint.
    assert not any(p.endswith("/john-does") or p.endswith("/jane-does") for p in john_paths | jane_paths)


def test_parse_oc_date_handles_the_real_date_formats_seen():
    assert _parse_oc_date("07/01/2014") == "2014-07-01"
    assert _parse_oc_date("5/12/86") == "1986-05-12"  # 2-digit year, must anchor to the past
    assert _parse_oc_date("Found 01/06/2014") == "2014-01-06"  # leading verb some entries have
    assert _parse_oc_date("Unknown") is None
    assert _parse_oc_date(None) is None


class _ListingAndDetailFetcher:
    """Serves the real listing pages and, for detail pages, maps a
    handful of known URLs to real fixtures while any other known-distinct
    URL gets a small synthetic page carrying a unique case number — real
    content for every one of the ~115 detail URLs on the real listings
    isn't fetched here, but this still exercises the real dedup logic
    against genuine duplicate URLs for the same real case."""

    def __init__(self):
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        if url == LISTING_URLS["john-does"]:
            return _read("listing_john_does.html")
        if url == LISTING_URLS["jane-does"]:
            return _read("listing_jane_does.html")
        if url.endswith("/john-does/14"):
            return _read("detail_14-02614-KI.html")
        if url.endswith("/jane-does/14"):
            return _read("detail_14-00097-WI.html")
        # Two different real URLs for the SAME real case (86-02355-ER),
        # confirmed live on 2026-12-02 — the whole reason this adapter
        # dedupes by the case number printed on the page, not by URL.
        if url.endswith("/john-does/86") or url.endswith("/unidentified-dead/john-does-21"):
            return _read("detail_86-02355-ER.html")
        # Any other real detail URL: a synthetic page with a case number
        # unique to that URL, so it still counts as its own record.
        digest = str(abs(hash(url)) % 900000 + 100000)
        return f"""
        <html><body>
        CORONER CASE NUMBER: {digest[:2]}-{digest[2:]}-XX SEX: Male RACE: Unknown
        DATE of DEATH: Unknown AGE Est. : Unknown EYES: Unknown HAIR: Unknown
        HGT. Inches: Unknown WEIGHT LBS: Unknown
        <div>Content block block-sociallinksblock</div>
        </body></html>
        """.encode()


def test_adapter_parses_a_fully_filled_in_john_doe_case():
    fetcher = _ListingAndDetailFetcher()
    adapter = OrangeCountyUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "14-02614-KI"]
    assert record.record_type == RecordType.UNIDENTIFIED
    assert record.physical.sex == Sex.MALE
    assert record.physical.race_ethnicity == "Possibly White/Hispanic/Middle Eastern"
    assert record.physical.height_in_min == 71
    assert record.physical.weight_lb_min == 183
    assert record.physical.hair_color == "Gray/Brown"
    assert record.physical.eye_color == "Brown"
    assert record.event.event_date.isoformat() == "2014-07-01"
    assert record.event.state == "CA"
    assert record.event.county == "Orange County"
    assert "tattoos: None" not in " ".join(record.physical.distinctive_features)
    assert any("jewelry:" in f for f in record.physical.distinctive_features)


def test_adapter_handles_mixed_case_labels_and_unknown_fields():
    """Jane Doe case 14-00097-WI uses 'DATE OF DEATH' (all caps, unlike
    the John Doe case's 'DATE of DEATH') and has several 'Unknown'
    fields that must come through as None, not the literal text."""
    fetcher = _ListingAndDetailFetcher()
    adapter = OrangeCountyUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "14-00097-WI"]
    assert record.physical.sex == Sex.FEMALE
    assert record.physical.race_ethnicity is None
    assert record.physical.height_in_min is None
    assert record.physical.weight_lb_min is None
    assert record.physical.hair_color is None
    assert record.event.event_date.isoformat() == "2014-01-06"
    assert record.physical.age_min == 30
    assert record.physical.age_max == 60
    assert any("features: skeletal remains" in f.lower() for f in record.physical.distinctive_features)


def test_adapter_parses_a_combined_age_range_and_two_digit_year():
    fetcher = _ListingAndDetailFetcher()
    adapter = OrangeCountyUnidentifiedAdapter(fetcher=fetcher)
    [record] = [r for r in adapter.load() if r.source_case_id == "86-02355-ER"]
    assert record.physical.age_min == 30
    assert record.physical.age_max == 45
    assert record.event.event_date.isoformat() == "1986-05-12"


def test_adapter_dedupes_the_same_case_reached_via_two_different_urls():
    """86-02355-ER is linked from both /john-does/86 (legacy-style) and
    /john-does-21 (current-style) on the real listing page — confirmed
    live on 2026-12-02. Must appear exactly once in the output, keyed by
    the case number printed on the page rather than by URL."""
    fetcher = _ListingAndDetailFetcher()
    adapter = OrangeCountyUnidentifiedAdapter(fetcher=fetcher)
    records = adapter.load()
    matches = [r for r in records if r.source_case_id == "86-02355-ER"]
    assert len(matches) == 1


def test_adapter_uses_a_cached_detail_fetcher_when_no_fetcher_is_injected():
    """Regression for the same class of bug fixed in ca_doj_missing on
    2026-12-01: this source's two listing pages link to ~115 distinct
    URLs for only ~44 real cases (old vs current path prefix), so without
    a cache every run would re-fetch all of them for nothing new."""
    cache_dir = Path("/tmp") / "orange_county_test_cache_unused"
    adapter = OrangeCountyUnidentifiedAdapter(detail_cache_dir=cache_dir)
    assert adapter.detail_fetcher.cache_dir == cache_dir
    assert adapter.detail_fetcher is not adapter.fetcher
