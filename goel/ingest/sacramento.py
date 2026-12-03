"""
Sacramento County Coroner's "Unidentified Deceased Persons" adapter
(coroner.saccounty.gov).

Found while looking for more California unidentified-persons data: CA
DOJ's own "Featured Unidentified Persons" page only carries 7 curated
cases statewide (see ca_doj.py's module docstring — states run full
internal matching programs and only release a small public subset), but
individual county coroners publish their own full lists. Sacramento's is
a clean, stable, HTML-scraping-friendly example: 43 cases as of
2026-12-01, each on its own detail page with the same labeled fields
(Race, Gender, Age, Height, Weight, Eyes, Hair, Date Found, Date of
Death, Case Information, Scars-Marks-Tattoos, Clothing, Jewelry, Other
Distinguishing Characteristics).

Same deliberate exception to goel/ingest/open_feed.py's "no page-scraping"
default as ca_doj.py, made for the same reasons: this host has no
robots.txt at all (checked 2026-12-01 — a 404, not a disallow, so
standard crawler convention is "no restrictions stated"), this is
official county government content published for exactly the purpose
this project serves, and the project still applies a polite delay
between requests even though the host states none.

Unlike CA DOJ's ~3,200-person missing list, 43 cases is small enough to
fetch every detail page in a single run — no incremental-enrichment
state file needed (contrast with ca_doj.py's CaliforniaMissingPersonsAdapter).

Note: at least one case here (05-01467) is also one of CA DOJ's 7
featured cases, so a real match in this project's candidate report may
show up as two separate (but ultimately redundant) rows — a known
limitation. It isn't worse than reality: these genuinely are two public
agencies independently publishing the same case, which is itself part of
why unidentified-persons data is scarce and fragmented in the first
place.
"""

from __future__ import annotations

import re

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.ingest.ca_doj import _labeled_fields, _strip_html
from goel.ingest.fetch import PoliteFetcher
from goel.ingest.text_parse import normalize_sex, parse_feet_inches, parse_mdy_date
from goel.schema import PersonRecord

BASE = "https://coroner.saccounty.gov"
LISTING_URL = f"{BASE}/us/en/unidentified-deceased-persons.html"
DETAIL_URL_PREFIX = f"{BASE}/content/cor/us/en/unidentified-deceased-persons/"

_DETAIL_LINK_PATTERN = re.compile(
    r'href="(/content/cor/us/en/unidentified-deceased-persons/case-[0-9A-Za-z-]+-unidentified-deceased-person\.html)"'
)
_DETAIL_LABELS = [
    "Race", "Gender", "Estimated Age", "Age", "Height", "Weight", "Eyes", "Hair",
    "Date Found", "Date of Death", "Case Information", "Scars-Marks-Tattoos",
    "Clothing", "Jewelry", "Other Distinguishing Characteristics", "Sketch", "Identified",
]
_DETAIL_STOPS = ["Attachments", "Policies"]

_CASE_ID_PATTERN = re.compile(r"case-([0-9A-Za-z-]+)-unidentified-deceased-person\.html$")


def _none_if_unknown(value: str | None) -> str | None:
    if not value or value.strip().lower() == "unknown":
        return None
    return value.strip()


def _parse_age(value: str | None) -> tuple[int | None, int | None]:
    """"59 years old" -> (59, 59); "Unknown"/"Adult"/"Child" (no number) ->
    (None, None) — those two are a coarse life-stage label, not a real
    age estimate, and we don't want to guess a range for them."""
    value = _none_if_unknown(value)
    if not value:
        return None, None
    m = re.search(r"\d+", value)
    if not m:
        return None, None
    age = int(m.group())
    return age, age


class SacramentoUnidentifiedAdapter(SourceAdapter):
    source_name = "sacramento_unidentified"

    def __init__(
        self,
        fetcher: PoliteFetcher | None = None,
        listing_url: str = LISTING_URL,
    ):
        self.fetcher = fetcher or PoliteFetcher()
        self.listing_url = listing_url

    def load(self) -> list[PersonRecord]:
        listing_html = self.fetcher.get(self.listing_url).decode("utf-8", errors="replace")
        detail_paths = sorted({m.group(1) for m in _DETAIL_LINK_PATTERN.finditer(listing_html)})

        records = []
        for path in detail_paths:
            url = BASE + path
            try:
                records.append(self._fetch_and_parse(url))
            except (KeyError, ValueError) as e:
                print(f"[warn] sacramento_unidentified: skipping {url}: {e}")
        return records

    def _fetch_and_parse(self, url: str) -> PersonRecord:
        html = self.fetcher.get(url).decode("utf-8", errors="replace")
        # Sacramento's CMS sprinkles zero-width spaces (U+200B) into
        # field values ("Hair: ​Brown/Gray") — harmless to a
        # browser, but left uncleaned they'd end up embedded in every
        # value that follows one.
        text = _strip_html(html).replace("​", "")
        fields = _labeled_fields(text, _DETAIL_LABELS, extra_stops=_DETAIL_STOPS)

        case_match = _CASE_ID_PATTERN.search(url)
        case_id = case_match.group(1) if case_match else url

        age_min, age_max = _parse_age(fields.get("Estimated Age") or fields.get("Age"))
        height = parse_feet_inches(_none_if_unknown(fields.get("Height")))
        weight_match = re.search(r"\d+", _none_if_unknown(fields.get("Weight")) or "")
        weight = int(weight_match.group()) if weight_match else None

        death_date = parse_mdy_date(_none_if_unknown(fields.get("Date of Death")))
        found_date = parse_mdy_date(_none_if_unknown(fields.get("Date Found")))
        # Date of death is exact when known; date found is only a proxy
        # for it (remains can be found well after death), so falling
        # back to it is flagged as an estimate.
        event_date = death_date or found_date
        event_date_is_estimate = event_date is not None and death_date is None

        features = []
        for key in ("Scars-Marks-Tattoos", "Jewelry", "Other Distinguishing Characteristics"):
            value = _none_if_unknown(fields.get(key))
            if value:
                features.append(f"{key.lower()}: {value}")
        clothing = _none_if_unknown(fields.get("Clothing"))
        if clothing:
            features.append("clothing: " + clothing)

        mapped = {
            "case_id": case_id,
            "type": "unidentified",
            "sex": normalize_sex(fields.get("Gender")),
            "age_min": age_min,
            "age_max": age_max,
            "height_in_min": height,
            "height_in_max": height,
            "weight_lb_min": weight,
            "weight_lb_max": weight,
            "race_ethnicity": _none_if_unknown(fields.get("Race")),
            "hair_color": _none_if_unknown(fields.get("Hair")),
            "eye_color": _none_if_unknown(fields.get("Eyes")),
            "distinctive_features": features,
            "event_date": event_date,
            "event_date_is_estimate": event_date_is_estimate,
            "narrative": fields.get("Case Information"),
            "state": "CA",
            "county": "Sacramento County",
            "source_url": url,
        }
        return person_record_from_mapping(mapped, self.source_name)
