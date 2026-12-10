"""
Tests for both California DOJ adapters, built around real HTML pages
fetched on 2026-11-30 (saved in tests/fixtures/ca_doj/, not hand-written)
— see goel/ingest/ca_doj.py's module docstring for why these are
HTML-scraping adapters at all.
"""

import json
from pathlib import Path

from goel.ingest.ca_doj import (
    CaliforniaMissingPersonsAdapter,
    CaliforniaUnidentifiedAdapter,
    _compute_age,
    _parse_detail_height,
    _parse_quoted_height_range,
)
from goel.schema import RecordType, Sex

FIXTURES = Path(__file__).parent / "fixtures" / "ca_doj"


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# ------------------------------------------------------------- unidentified


class _StubFetcher:
    def __init__(self, body: bytes):
        self.body = body

    def get(self, url):
        return self.body


def test_unidentified_adapter_parses_all_real_entries():
    adapter = CaliforniaUnidentifiedAdapter(fetcher=_StubFetcher(_read("featured_unidentified.html")))
    records = adapter.load()
    assert len(records) == 7
    assert all(r.record_type == RecordType.UNIDENTIFIED for r in records)
    assert all(r.event.state == "CA" for r in records)


def test_unidentified_adapter_parses_one_entry_fully():
    adapter = CaliforniaUnidentifiedAdapter(fetcher=_StubFetcher(_read("featured_unidentified.html")))
    [first, *_] = adapter.load()
    assert first.source_case_id == "2026-13873"
    assert first.physical.sex == Sex.FEMALE
    assert first.physical.age_min == 8
    assert first.physical.age_max == 12
    assert first.physical.hair_color == "Dark Brown"
    assert first.event.county == "Los Angeles County"
    assert "Red Christmas sweatshirt" in " ".join(first.physical.distinctive_features)
    assert "Dominguez Channel" in first.narrative


def test_unidentified_adapter_handles_year_only_date_as_an_estimate():
    adapter = CaliforniaUnidentifiedAdapter(fetcher=_StubFetcher(_read("featured_unidentified.html")))
    records = adapter.load()
    year_range_case = next(r for r in records if r.source_case_id == "1976-04631")
    assert year_range_case.event.event_date.isoformat() == "1975-01-01"
    assert year_range_case.event.event_date_is_estimate is True


def test_unidentified_adapter_handles_full_date_as_exact():
    adapter = CaliforniaUnidentifiedAdapter(fetcher=_StubFetcher(_read("featured_unidentified.html")))
    records = adapter.load()
    exact_case = next(r for r in records if r.source_case_id == "0501467")
    assert exact_case.event.event_date.isoformat() == "2005-02-10"
    assert exact_case.event.event_date_is_estimate is False


def test_quoted_height_range_handles_typographic_quotes():
    assert _parse_quoted_height_range("4’3” – 4’9”") == (51, 57)
    assert _parse_quoted_height_range("5'03\"") == (63, 63)
    assert _parse_quoted_height_range(None) == (None, None)


# ------------------------------------------------------------------ missing


class _ListingAndDetailFetcher:
    """Serves the real search-results page 1 for the listing, and either
    of two real detail pages by name; any other page request returns an
    empty result set so pagination stops after page 1."""

    def __init__(self):
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        if "page=" in url:
            return b"<html></html>"
        if url.endswith("/majestees-aaron"):
            return _read("detail_majestees_aaron.html")
        if url.endswith("/eddie-charles-aaron"):
            return _read("detail_eddie_aaron.html")
        if url == "https://oag.ca.gov/missing/search":
            return _read("search_page1.html")
        return _read("detail_majestees_aaron.html")  # any other detail page in the listing


def test_missing_adapter_parses_the_real_listing_page(tmp_path):
    fetcher = _ListingAndDetailFetcher()
    adapter = CaliforniaMissingPersonsAdapter(
        fetcher=fetcher, max_detail_fetches=0, enriched_state_path=tmp_path / "enriched.json"
    )
    records = adapter.load()
    assert len(records) == 20
    assert all(r.record_type == RecordType.MISSING for r in records)
    assert all(r.event.state == "CA" for r in records)
    names = {r.name for r in records}
    assert "Majestees Aaron" in names
    assert "Eddie Charles Aaron" in names


def test_missing_adapter_enriches_with_real_detail_page_when_budget_allows(tmp_path):
    fetcher = _ListingAndDetailFetcher()
    adapter = CaliforniaMissingPersonsAdapter(
        fetcher=fetcher, max_detail_fetches=1, enriched_state_path=tmp_path / "enriched.json"
    )
    records = adapter.load()
    majestees = next(r for r in records if r.name == "Majestees Aaron")
    # the listing alone has no age/height/weight/last-seen-date — only a
    # detail-page fetch fills these in
    assert majestees.physical.age_min == 35
    assert majestees.physical.height_in_min == 66
    assert majestees.event.event_date.isoformat() == "2011-05-24"
    assert majestees.event.location_text == "Hayward"


def test_missing_adapter_recognizes_the_plural_tattoos_label_variant(tmp_path):
    """Regression for a real false positive flagged 2026-12-10: William
    Blanco's real detail page uses "Scars/Marks/Tattoos:" (plural) in its
    filled-in content, but _DETAIL_LABELS only had the singular form.
    Since that label wasn't recognized as a field boundary, "Date Last
    Seen"'s value swallowed everything up to the next recognized label
    ("04/30/1992 Scars/Marks/Tattoos: W tattoo on left arm"), which then
    failed strict MM/DD/YYYY parsing and silently became None — in turn
    breaking age computation (needs both DOB and event_date) and hiding
    a real distinctive feature from matching entirely."""

    class _StubFetcher:
        def get(self, url):
            return _read("detail_william_blanco.html")

    adapter = CaliforniaMissingPersonsAdapter(fetcher=_StubFetcher())
    item = {
        "detail_path": "/missing/person/william-sigfredo-blanco",
        "name": "William Sigfredo Blanco", "dob": None, "race": "Hispanic", "sex": "Male",
    }
    detail = adapter._fetch_detail("https://oag.ca.gov/missing/person/william-sigfredo-blanco")
    record = adapter._to_record(item, detail)

    assert record.event.event_date.isoformat() == "1992-04-30"
    assert record.physical.age_min == 29
    assert any("tattoo" in f.lower() for f in record.physical.distinctive_features)


def test_missing_adapter_respects_the_per_run_detail_fetch_budget(tmp_path):
    fetcher = _ListingAndDetailFetcher()
    adapter = CaliforniaMissingPersonsAdapter(
        fetcher=fetcher, max_detail_fetches=1, enriched_state_path=tmp_path / "enriched.json"
    )
    adapter.load()
    detail_fetches = [c for c in fetcher.calls if "/person/" in c]
    assert len(detail_fetches) == 1  # not 20 — one per record would blow the crawl-delay budget


def test_missing_adapter_persists_enriched_state_across_runs(tmp_path):
    state_path = tmp_path / "enriched.json"
    fetcher = _ListingAndDetailFetcher()

    # Run 1: budget of 1 enriches exactly one new person, saved to disk.
    CaliforniaMissingPersonsAdapter(
        fetcher=fetcher, max_detail_fetches=1, enriched_state_path=state_path
    ).load()
    assert state_path.exists()
    first_run_enriched = set(json.loads(state_path.read_text()))
    assert len(first_run_enriched) == 1

    # Run 2: a fresh adapter instance (as a real daily run would be) with
    # the same state file re-enriches the one already-done person for
    # free (no budget spent) and uses its budget of 1 on someone new.
    fetcher2 = _ListingAndDetailFetcher()
    CaliforniaMissingPersonsAdapter(
        fetcher=fetcher2, max_detail_fetches=1, enriched_state_path=state_path
    ).load()
    second_run_enriched = set(json.loads(state_path.read_text()))
    assert len(second_run_enriched) == 2
    assert first_run_enriched < second_run_enriched  # strictly grew, old entry kept
    detail_fetches = [c for c in fetcher2.calls if "/person/" in c]
    assert len(detail_fetches) == 2  # 1 free re-fetch of the cached one + 1 new


def test_missing_adapter_caches_detail_pages_on_disk_when_no_fetcher_is_injected(tmp_path):
    """Regression for the real 2026-12-01 production run: when no
    fetcher is injected (the real daily-run path, used by registry.py),
    a fetched detail page must land in detail_cache_dir so re-confirming
    an already-enriched page on a later run reads it from disk instead
    of the network. Without this, 309 already-enriched pages at the
    host's 10s crawl-delay ate ~51 minutes of a 2-hour run before any new
    page got fetched — and that only grows as more pages get enriched."""
    cache_dir = tmp_path / "detail_cache"
    adapter = CaliforniaMissingPersonsAdapter(
        max_detail_fetches=0, enriched_state_path=tmp_path / "enriched.json", detail_cache_dir=cache_dir
    )
    assert adapter.detail_fetcher.cache_dir == cache_dir
    assert adapter.detail_fetcher is not adapter.fetcher


def test_missing_adapter_without_detail_has_demographics_but_no_event_date(tmp_path):
    fetcher = _ListingAndDetailFetcher()
    adapter = CaliforniaMissingPersonsAdapter(
        fetcher=fetcher, max_detail_fetches=0, enriched_state_path=tmp_path / "enriched.json"
    )
    [record] = [r for r in adapter.load() if r.name == "Taylor Abarca"]
    assert record.physical.sex == Sex.FEMALE
    assert record.physical.race_ethnicity == "Hispanic"
    assert record.event.event_date is None  # no detail fetch happened — honestly incomplete, not guessed


def test_compute_age_uses_exact_dob_not_todays_date():
    assert _compute_age("1976-03-04", "2011-05-24") == 35
    assert _compute_age("1951-12-25", "2026-10-31") == 74  # birthday hasn't happened yet this year
    assert _compute_age("1990-01-01", None) is None  # no last-seen date -> no guess
    assert _compute_age(None, "2020-01-01") is None


def test_parse_detail_height():
    assert _parse_detail_height("5 6") == 66
    assert _parse_detail_height("6 3") == 75
    assert _parse_detail_height(None) is None


def test_missing_adapter_listing_pagination_stops_on_empty_page(tmp_path):
    fetcher = _ListingAndDetailFetcher()
    adapter = CaliforniaMissingPersonsAdapter(
        fetcher=fetcher, max_detail_fetches=0, max_listing_pages=50, enriched_state_path=tmp_path / "enriched.json"
    )
    adapter.load()
    listing_calls = [c for c in fetcher.calls if "/search" in c and "/person/" not in c]
    assert len(listing_calls) == 2  # page 1 (20 real results) + page 2 (empty -> stop)
