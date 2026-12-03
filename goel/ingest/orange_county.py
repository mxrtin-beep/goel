"""
Orange County (CA) Sheriff-Coroner's "Unidentified Dead" adapter
(ocsheriff.gov).

Found the same way as sacramento.py: CA DOJ's own "Featured Unidentified
Persons" page only carries 7 curated cases statewide, so individual county
coroners' own full lists are where the real volume is. Orange County
publishes two listing pages (John Does, Jane Does), each linking to one
detail page per case — 44 cases total as of 2026-12-02 (31 John Does, 13
Jane Does). Same deliberate exception to goel/ingest/open_feed.py's
"no page-scraping" default as ca_doj.py and sacramento.py: official county
government content published for exactly this project's purpose, and this
host's own robots.txt (checked 2026-12-02) doesn't disallow this path.

Two quirks this adapter works around:

1. The site has been through a URL restructuring: detail pages are
   reachable under BOTH an old path prefix
   (field-operations-investigations-command) and the current one
   (investigations-special-operations-command), and the SAME case can
   appear on the listing page under both a "/john-does/NN" style URL and
   a "/john-does-NN" style URL — sometimes both pointing at the same case,
   sometimes one is stale. Rather than trust the URL to identify a case,
   this adapter dedupes by the case number actually printed inside each
   fetched detail page (CORONER CASE NUMBER), keeping the first copy seen
   and skipping any later URL that turns out to be the same case.
2. Field labels aren't fully consistent between cases — "DATE of DEATH"
   vs "DATE OF DEATH", a combined "AGE Est. : 30-45" vs separate
   "AGE Est. LOW" / "AGE Est. HIGH" — so label matching here is
   case-insensitive (unlike goel/ingest/ca_doj.py's _labeled_fields),
   and age parsing checks both forms.
"""

from __future__ import annotations

import re
from pathlib import Path

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.ingest.fetch import PoliteFetcher
from goel.ingest.text_parse import normalize_sex
from goel.schema import PersonRecord

BASE = "https://www.ocsheriff.gov"

# This source's two listing pages link to roughly 2.5x as many distinct
# URLs as there are real cases (old vs current path prefix, "/john-does/NN"
# vs "/john-does-NN" — see module docstring), and unlike ca_doj_missing
# there's no per-case "already seen" state file, so every single run would
# otherwise re-fetch all ~115 of them over the network for nothing new.
# Detail pages, once fetched, never change, so they get their own cached
# fetcher — same fix and same reasoning as ca_doj.py's DEFAULT_DETAIL_CACHE_DIR
# (found there on 2026-12-01 after it stalled a production run).
DEFAULT_DETAIL_CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "orange_county_detail_cache"
_PATH_PREFIX = "/commands-divisions/investigations-special-operations-command/coroner/unidentified-dead"
LISTING_URLS = {
    "john-does": f"{BASE}{_PATH_PREFIX}/john-does",
    "jane-does": f"{BASE}{_PATH_PREFIX}/jane-does",
}

# Matches a detail-page link under either the current or the legacy path
# prefix, on either the bare or "www." host, with either URL style
# ("/john-does/14" or "/john-does-21") — but not the bare listing link
# itself ("/john-does" with no suffix).
_DETAIL_LINK_PATTERN = re.compile(
    r'href="(?:https?://)?(?:www\.)?ocsheriff\.gov'
    r"(/commands-divisions/(?:investigations-special-operations-command|field-operations-investigations-command)"
    r'/coroner/unidentified-dead/(?:john-does|jane-does)(?:-\d+|/[\w-]+))"'
)

# End-of-real-content marker: every detail page's labeled-field block is
# immediately followed by this Drupal "Share This" block boilerplate, so
# truncating here keeps nav/footer menu text (hundreds of unrelated
# labels) out of the field extraction entirely, rather than trying to
# stop each field at the right label.
_CONTENT_END_MARKER = "Content block block-sociallinksblock"

_LABELS = [
    "CORONER CASE NUMBER", "SEX", "RACE", "DATE of DEATH", "DATE OF DEATH",
    "DEATH CLASSIFICATION", "AGE Est. LOW", "AGE Est. HIGH", "AGE Est.",
    "EYES", "HAIR", "HGT. Inches", "WEIGHT LBS", "PHYSIQUE", "CITY OF DEATH",
    "LOCATION FOUND", "TATTOOS", "JEWELRY", "FEATURES", "TEETH/CONDITION", "PRINTS",
]

_CASE_NUMBER_PATTERN = re.compile(r"\d{2}-\d{4,6}-[A-Z]{1,3}")


def _strip_html(html: str) -> str:
    text = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    text = re.sub(r"<script.*?</script>", "", text, flags=re.DOTALL)
    text = re.sub(r"<style.*?</style>", "", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&#039;", "'").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text)


def _labeled_fields_ci(text: str, labels: list[str]) -> dict[str, str]:
    """Like ca_doj.py's _labeled_fields, but case-insensitive (this
    source doesn't consistently capitalize its own labels) and tolerant
    of a space before the colon (seen on "AGE Est. : 30-45") — keys come
    back upper-cased so callers don't have to guess which case was used
    on a given page."""
    alt = "|".join(re.escape(l) for l in labels)
    pattern = re.compile(rf"({alt})\s*:\s*(.*?)(?=\s*(?:{alt})\s*:|\s*$)", re.IGNORECASE)
    out: dict[str, str] = {}
    for m in pattern.finditer(text):
        value = m.group(2).strip()
        if value:
            out[m.group(1).upper()] = value
    return out


def _none_if_blank(value: str | None) -> str | None:
    if not value or value.strip().lower() in ("unknown", "none"):
        return None
    return value.strip()


def _parse_oc_date(value: str | None) -> str | None:
    """"07/01/2014" -> "2014-07-01"; "5/12/86" -> "1986-05-12" (2-digit
    year, anchored against the current year so cases stay in the past);
    "Found 01/06/2014" -> "2014-01-06" (strip a leading verb some entries
    have)."""
    value = _none_if_blank(value)
    if not value:
        return None
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", value)
    if not m:
        return None
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year < 100:
        import datetime

        current_2digit = datetime.date.today().year % 100
        year += 2000 if year <= current_2digit else 1900
    try:
        import datetime

        return datetime.date(year, month, day).isoformat()
    except ValueError:
        return None


def _parse_age(fields: dict[str, str]) -> tuple[int | None, int | None]:
    low = _none_if_blank(fields.get("AGE EST. LOW"))
    high = _none_if_blank(fields.get("AGE EST. HIGH"))
    if low or high:
        low_n = int(low) if low and low.isdigit() else None
        high_n = int(high) if high and high.isdigit() else None
        return low_n, high_n
    combined = _none_if_blank(fields.get("AGE EST."))
    if not combined:
        return None, None
    m = re.match(r"(\d+)\s*-\s*(\d+)", combined)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(r"(\d+)", combined)
    if m:
        age = int(m.group(1))
        return age, age
    return None, None


def _parse_int(value: str | None) -> int | None:
    value = _none_if_blank(value)
    if not value:
        return None
    m = re.match(r"\d+", value)
    return int(m.group()) if m else None


class OrangeCountyUnidentifiedAdapter(SourceAdapter):
    source_name = "orange_county_unidentified"

    def __init__(
        self,
        fetcher: PoliteFetcher | None = None,
        listing_urls: dict[str, str] = LISTING_URLS,
        detail_fetcher: PoliteFetcher | None = None,
        detail_cache_dir: str | Path = DEFAULT_DETAIL_CACHE_DIR,
    ):
        # Listing pages stay uncached (cheap — 2 requests/run — and it's
        # how a new or removed case would get noticed). detail_fetcher
        # defaults to `fetcher` when the caller passed one explicitly, so
        # a test that injects a single stub fetcher for everything still
        # sees every call; only the real production path (no fetcher
        # injected at all) gets the on-disk cache.
        self.fetcher = fetcher or PoliteFetcher()
        if detail_fetcher is not None:
            self.detail_fetcher = detail_fetcher
        elif fetcher is not None:
            self.detail_fetcher = fetcher
        else:
            self.detail_fetcher = PoliteFetcher(cache_dir=Path(detail_cache_dir))
        self.listing_urls = listing_urls

    def load(self) -> list[PersonRecord]:
        detail_urls: list[str] = []
        seen_paths = set()
        for listing_url in self.listing_urls.values():
            html = self.fetcher.get(listing_url).decode("utf-8", errors="replace")
            for m in _DETAIL_LINK_PATTERN.finditer(html):
                path = m.group(1)
                if path not in seen_paths:
                    seen_paths.add(path)
                    detail_urls.append(BASE + path)

        records = []
        seen_case_numbers = set()
        for url in detail_urls:
            try:
                record = self._fetch_and_parse(url)
            except (KeyError, ValueError) as e:
                print(f"[warn] orange_county_unidentified: skipping {url}: {e}")
                continue
            if record.source_case_id in seen_case_numbers:
                continue  # same case reachable via an old- and new-prefix URL
            seen_case_numbers.add(record.source_case_id)
            records.append(record)
        return records

    def _fetch_and_parse(self, url: str) -> PersonRecord:
        html = self.detail_fetcher.get(url).decode("utf-8", errors="replace")
        text = _strip_html(html)
        end = text.find(_CONTENT_END_MARKER)
        if end != -1:
            text = text[:end]
        fields = _labeled_fields_ci(text, _LABELS)

        case_id = fields.get("CORONER CASE NUMBER")
        if not case_id:
            m = _CASE_NUMBER_PATTERN.search(text)
            case_id = m.group() if m else url

        age_min, age_max = _parse_age(fields)
        height = _parse_int(fields.get("HGT. INCHES"))
        weight = _parse_int(fields.get("WEIGHT LBS"))
        event_date = _parse_oc_date(fields.get("DATE OF DEATH"))

        features = []
        for key in ("TATTOOS", "JEWELRY", "FEATURES", "TEETH/CONDITION", "PHYSIQUE"):
            value = _none_if_blank(fields.get(key))
            if value:
                features.append(f"{key.lower()}: {value}")

        location_bits = [b for b in (fields.get("CITY OF DEATH"), fields.get("LOCATION FOUND")) if _none_if_blank(b)]

        mapped = {
            "case_id": case_id,
            "type": "unidentified",
            "sex": normalize_sex(fields.get("SEX")),
            "age_min": age_min,
            "age_max": age_max,
            "height_in_min": height,
            "height_in_max": height,
            "weight_lb_min": weight,
            "weight_lb_max": weight,
            "race_ethnicity": _none_if_blank(fields.get("RACE")),
            "hair_color": _none_if_blank(fields.get("HAIR")),
            "eye_color": _none_if_blank(fields.get("EYES")),
            "distinctive_features": features,
            "event_date": event_date,
            "event_date_is_estimate": False,
            "narrative": fields.get("DEATH CLASSIFICATION"),
            "state": "CA",
            "county": "Orange County",
            "location_text": "; ".join(location_bits) or None,
            "source_url": url,
        }
        return person_record_from_mapping(mapped, self.source_name)
