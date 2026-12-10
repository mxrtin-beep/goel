"""
California DOJ Missing & Unidentified Persons adapters, from oag.ca.gov
(the Attorney General's Missing and Unidentified Persons program).

Found by the repo owner directly — oag.ca.gov/missing/search and
/missing/featured-unidentified-persons — not through open-data catalog
search, because this isn't an open-data portal: it's a server-rendered
Drupal site. That makes these HTML-scraping adapters, which is a
deliberate exception to goel/ingest/open_feed.py's "no page-scraping"
stance (see README's "Deliberate scope decisions"), made for this source
specifically because: robots.txt (checked 2026-11-30) explicitly permits
/missing/*; this is official government content published for exactly
the purpose this project serves (public identification assistance); and
the site states its own crawl-delay (10 seconds), which both adapters
below respect for this host specifically rather than the project-wide
5-second PoliteFetcher default.

Two different shapes of problem:

- CaliforniaUnidentifiedAdapter: the featured-unidentified-persons page
  is small (7 entries as of 2026-11-30, no pagination) and
  self-contained — every field we need is already in the listing text.
- CaliforniaMissingPersonsAdapter: the search page lists roughly 3,200
  people across roughly 160 pages, but only name/DOB/race/sex/case
  number/agency — the fields that matter for matching (date last seen,
  height, weight, hair/eye color) are on each person's own detail page.
  Fetching all ~3,200 detail pages at this host's 10-second crawl-delay
  would take about 9 hours — not something to do in one run. So this
  adapter always re-fetches the full listing (fast: ~160 pages, ~27
  minutes), but only fetches detail pages for a bounded batch of
  not-yet-cached people per run (MAX_DETAIL_FETCHES_PER_RUN) using
  PoliteFetcher.is_cached to skip ones it already has rather than
  tracking its own separate cursor. Starting from empty, a daily
  schedule finishes enriching the full backlog in a week or two, then
  it's just keeping pace with new listings. Until a person is enriched,
  their record has name/DOB/race/sex but no event_date — accurate, just
  incomplete, and never silently wrong.
"""

from __future__ import annotations

import json
import re
from datetime import date as date_cls
from datetime import datetime
from pathlib import Path

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.ingest.fetch import PoliteFetcher
from goel.ingest.text_parse import normalize_sex, parse_feet_inches, parse_int_range, parse_mdy_date
from goel.schema import PersonRecord

BASE = "https://oag.ca.gov"
UNIDENTIFIED_URL = f"{BASE}/missing/featured-unidentified-persons"
MISSING_SEARCH_URL = f"{BASE}/missing/search"

# oag.ca.gov's robots.txt states "Crawl-delay: 10" for all user agents.
CA_DOJ_MIN_DELAY_SECONDS = 10.0

MAX_DETAIL_FETCHES_PER_RUN = 300
MAX_LISTING_PAGES = 200  # safety cap; the real listing was ~160 pages as of 2026-11-30


def _strip_html(html: str) -> str:
    text = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    text = re.sub(r"<script.*?</script>", "", text, flags=re.DOTALL)
    text = re.sub(r"<style.*?</style>", "", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&#039;", "'").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text)


def _labeled_fields(text: str, labels: list[str], extra_stops: list[str] = ()) -> dict[str, str]:
    """Extract {label: value} from flattened "Label: value Label2: value2"
    text. `extra_stops` are boundary markers that end a value without
    being captured as fields themselves (page boilerplate like "Related
    information" that would otherwise get swallowed into whatever field
    precedes it). Relies on dict-comprehension's last-value-wins behavior
    to prefer a later, filled-in occurrence over an earlier empty
    template one — both CA DOJ page types render an unfilled label menu
    before the real content, and only the real one has a non-empty
    value. `\\s*` (not `\\s+`) before the next label in the lookahead
    because the empty template section sometimes has adjacent
    "Label1:Label2:" pairs with no real whitespace between them."""
    alt = "|".join(re.escape(l) for l in labels)
    stop_clause = f"(?:{alt}):"
    if extra_stops:
        stop_clause = f"(?:{stop_clause}|{'|'.join(re.escape(s) for s in extra_stops)})"
    pattern = re.compile(rf"({alt}):\s*(.*?)(?=\s*{stop_clause}|\s*$)")
    out: dict[str, str] = {}
    for m in pattern.finditer(text):
        value = m.group(2).strip()
        if value:
            out[m.group(1)] = value
    return out


# ------------------------------------------------------------- unidentified

_UP_LABELS = [
    "Estimated Date of Death", "Date of Death", "Sex", "Race", "Approximate Age", "Age",
    "Height", "Weight", "Hair", "Eyes", "Outstanding Features", "Dental", "Clothing",
    "Jewelry", "Other Identifier", "Scars/Marks/Tattoo", "Scars/Marks/Tattoos", "Summary",
    "Case #", "Contact", "Download as PDF", "Sketch", "Prepared by",
]
_COUNTY_PATTERN = re.compile(r"([A-Z][a-z.]+(?:\s[A-Z][a-z.]+)?\s+County)")


def _parse_quoted_height_range(value: str | None) -> tuple[int | None, int | None]:
    """"4'3” – 4'9”" or "5'03\"" -> inches. text_parse's parse_int_range
    can't be reused here: it would split on the dash between the two
    heights, but each half still needs parse_feet_inches, not int()."""
    if not value:
        return None, None
    normalized = value.translate(str.maketrans({"–": "-", "—": "-"}))
    if "-" in normalized:
        lo, hi = normalized.split("-", 1)
        return parse_feet_inches(lo), parse_feet_inches(hi)
    h = parse_feet_inches(normalized)
    return h, h


def _guess_up_date(value: str | None) -> tuple[str | None, bool]:
    """Unidentified-persons dates arrive at wildly varying precision
    ("August 2026", "1975 - 1976", "February 10, 2005"). Returns
    (iso_date_or_None, is_estimate) — only a full day-month-year counts
    as exact; a bare year (even from a range) anchors to Jan 1 of that
    year and is flagged as an estimate."""
    if not value:
        return None, False
    m = re.search(r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})", value)
    if m:
        try:
            d = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date()
            return d.isoformat(), False
        except ValueError:
            pass
    m = re.search(r"\b(\d{4})\b", value)
    if m:
        return date_cls(int(m.group(1)), 1, 1).isoformat(), True
    return None, True


class CaliforniaUnidentifiedAdapter(SourceAdapter):
    source_name = "ca_doj_unidentified"

    def __init__(self, fetcher: PoliteFetcher | None = None, url: str = UNIDENTIFIED_URL):
        self.fetcher = fetcher or PoliteFetcher(min_delay_seconds=CA_DOJ_MIN_DELAY_SECONDS)
        self.url = url

    def load(self) -> list[PersonRecord]:
        text = _strip_html(self.fetcher.get(self.url).decode("utf-8", errors="replace"))
        start = text.find("Featured Unidentified Persons")
        body = text[start:] if start != -1 else text
        chunks = body.split("Unidentified Deceased Victim")[1:]

        records = []
        for i, chunk in enumerate(chunks):
            try:
                records.append(self._to_record(chunk, i))
            except (KeyError, ValueError) as e:
                print(f"[warn] ca_doj_unidentified: skipping entry {i}: {e}")
        return records

    def _to_record(self, chunk: str, index: int) -> PersonRecord:
        fields = _labeled_fields(chunk, _UP_LABELS)

        case_id = fields.get("Case #") or f"featured-{index}"
        date_label = fields.get("Estimated Date of Death") or fields.get("Date of Death")
        event_date, is_estimate = _guess_up_date(date_label)

        summary = fields.get("Summary")
        county_match = _COUNTY_PATTERN.search(summary or "") or _COUNTY_PATTERN.search(fields.get("Contact") or "")
        county = county_match.group(1).strip() if county_match else None

        age_min, age_max = parse_int_range(fields.get("Approximate Age") or fields.get("Age"))
        height_min, height_max = _parse_quoted_height_range(fields.get("Height"))
        weight_min, weight_max = parse_int_range(fields.get("Weight"))

        features = []
        for key in ("Outstanding Features", "Scars/Marks/Tattoo", "Scars/Marks/Tattoos", "Jewelry", "Other Identifier"):
            if fields.get(key):
                features.append(f"{key.lower()}: {fields[key]}")
        if fields.get("Clothing"):
            features.append("clothing: " + fields["Clothing"])
        if fields.get("Dental"):
            features.append("dental: " + fields["Dental"])

        mapped = {
            "case_id": case_id,
            "type": "unidentified",
            "sex": normalize_sex(fields.get("Sex")),
            "age_min": age_min,
            "age_max": age_max,
            "height_in_min": height_min,
            "height_in_max": height_max,
            "weight_lb_min": weight_min,
            "weight_lb_max": weight_max,
            "race_ethnicity": fields.get("Race"),
            "hair_color": fields.get("Hair"),
            "eye_color": fields.get("Eyes"),
            "distinctive_features": features,
            "event_date": event_date,
            "event_date_is_estimate": is_estimate,
            "narrative": summary,
            "state": "CA",
            "county": county,
            "source_url": self.url,
        }
        return person_record_from_mapping(mapped, self.source_name)


# ----------------------------------------------------------------- missing

_LISTING_ENTRY_PATTERN = re.compile(
    r'<a href="(/missing/person/[^"]+)">([^<]+)</a>.*?'
    r"DOB:\s*</strong>\s*<span[^>]*>([^<]+)</span>.*?"
    r"Race:\s*</strong>\s*([^<]+?)\s*<br\s*/?>.*?"
    r"Sex:\s*</strong>\s*([^<]+?)\s*<br",
    re.DOTALL,
)

_DETAIL_LABELS = [
    "Sex", "Race", "Hair Color", "Eye Color", "Height", "Weight", "Date of Birth",
    "Clothing", "Scars/Marks/Tattoo", "Scars/Marks/Tattoos", "Jewelry", "Other Identifier",
    "Date Last Seen", "Missing Since", "Dental X-rays Available?",
    "Contact Reporting Agency", "Contact Agency", "Phone Number", "Case Number",
]
# Page boilerplate that would otherwise get swallowed into whichever
# field precedes it (the footer nav after "Case Number: 11-09354", the
# vehicle/suspect sections between "Scars/Marks/Tattoo:" and the next
# real label) — see _labeled_fields' extra_stops.
_DETAIL_STOPS = [
    "Related information", "Note", "Vehicle Information", "Suspect", "Report Type",
    "Dental X-rays Available",  # the empty-template section omits the "?" the real label has
]
_LAST_SEEN_CITY_PATTERN = re.compile(r"last seen on [^.]*? in ([A-Za-z\s.'-]+?)\.")


def _compute_age(dob_iso: str | None, as_of_iso: str | None) -> int | None:
    """Exact age at `as_of_iso` from an exact date of birth — more precise
    than an age *range* alone, since we have a real DOB here. Deliberately
    NOT computed against today's date when
    as_of_iso is unknown: for a case that's been open for years, "age
    today" is a materially different (and wrong) basis for matching
    against remains that may have been found long ago."""
    if not dob_iso or not as_of_iso:
        return None
    try:
        dob = date_cls.fromisoformat(dob_iso)
        as_of = date_cls.fromisoformat(as_of_iso)
    except ValueError:
        return None
    age = as_of.year - dob.year - ((as_of.month, as_of.day) < (dob.month, dob.day))
    return age if age >= 0 else None


def _parse_detail_height(value: str | None) -> int | None:
    """Detail pages give height as two bare numbers, "5 6" -> 5'6"."""
    if not value:
        return None
    m = re.match(r"\s*(\d+)\s+(\d+)", value)
    if not m:
        return None
    return int(m.group(1)) * 12 + int(m.group(2))


def _parse_detail_weight(value: str | None) -> int | None:
    if not value:
        return None
    m = re.match(r"\s*(\d+)", value)
    return int(m.group(1)) if m else None


DEFAULT_ENRICHED_STATE_PATH = (
    Path(__file__).resolve().parent.parent.parent / "data" / "ca_doj_missing_enriched.json"
)
# Detail pages are re-fetched every run (the record has to be rebuilt from
# the page's fields each time, since only the *path*, not the parsed
# fields, is persisted in enriched_state_path above) — but a page already
# in enriched_state_path never changes, so there's no reason to hit the
# network for it again. Without this cache, re-confirming already-enriched
# pages costs 10s/page and grows every day as more get enriched, eventually
# consuming the whole run before any new page gets fetched (hit in
# practice on 2026-12-01 with 309 already-enriched pages: ~51 minutes of
# the 2-hour run spent re-fetching pages we already had, for nothing new).
DEFAULT_DETAIL_CACHE_DIR = (
    Path(__file__).resolve().parent.parent.parent / "data" / "ca_doj_detail_cache"
)


def _load_enriched_state(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        return set(json.loads(path.read_text()))
    except (json.JSONDecodeError, OSError):
        return set()


def _save_enriched_state(path: Path, enriched: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(enriched), indent=2) + "\n")


class CaliforniaMissingPersonsAdapter(SourceAdapter):
    source_name = "ca_doj_missing"

    def __init__(
        self,
        fetcher: PoliteFetcher | None = None,
        search_url: str = MISSING_SEARCH_URL,
        max_detail_fetches: int = MAX_DETAIL_FETCHES_PER_RUN,
        max_listing_pages: int = MAX_LISTING_PAGES,
        enriched_state_path: str | Path = DEFAULT_ENRICHED_STATE_PATH,
        detail_fetcher: PoliteFetcher | None = None,
        detail_cache_dir: str | Path = DEFAULT_DETAIL_CACHE_DIR,
    ):
        # Listing pages are deliberately NOT cached: they're how new
        # people and removals get noticed day to day, so they need a
        # real fetch every run. Detail pages, once enriched, never
        # change, so they get their own cached fetcher — defaulting to
        # `fetcher` (not a second real network fetcher) when the caller
        # passed one explicitly, so a test or script that injects a
        # single stub fetcher for everything still sees every call.
        self.fetcher = fetcher or PoliteFetcher(min_delay_seconds=CA_DOJ_MIN_DELAY_SECONDS)
        if detail_fetcher is not None:
            self.detail_fetcher = detail_fetcher
        elif fetcher is not None:
            self.detail_fetcher = fetcher
        else:
            self.detail_fetcher = PoliteFetcher(
                min_delay_seconds=CA_DOJ_MIN_DELAY_SECONDS, cache_dir=Path(detail_cache_dir)
            )
        self.search_url = search_url
        self.max_detail_fetches = max_detail_fetches
        self.max_listing_pages = max_listing_pages
        self.enriched_state_path = Path(enriched_state_path)

    def load(self) -> list[PersonRecord]:
        # NOTE: this adapter has a side effect other SourceAdapters don't —
        # it reads and rewrites enriched_state_path. PoliteFetcher's
        # on-disk HTTP cache (cache_dir) isn't a fit for tracking this
        # across days: it would need the full ~75KB HTML of every one of
        # ~3,200 detail pages to persist (hundreds of MB, not something
        # to commit to git), where this only needs ~3,200 short strings
        # (a few hundred KB) — small enough to track directly and check
        # into the repo alongside data/goel.db, so "already enriched"
        # survives between CI runs the same way the rest of the database
        # does.
        enriched = _load_enriched_state(self.enriched_state_path)
        listing = self._fetch_listing()
        records = []
        detail_fetches_used = 0
        for item in listing:
            try:
                detail_path = item["detail_path"]
                detail_fields = None
                if detail_path in enriched:
                    detail_fields = self._fetch_detail(BASE + detail_path)
                elif detail_fetches_used < self.max_detail_fetches:
                    detail_fields = self._fetch_detail(BASE + detail_path)
                    detail_fetches_used += 1
                    enriched.add(detail_path)
                records.append(self._to_record(item, detail_fields))
            except (KeyError, ValueError) as e:
                print(f"[warn] ca_doj_missing: skipping {item.get('name', '<unknown>')!r}: {e}")
        _save_enriched_state(self.enriched_state_path, enriched)
        print(
            f"[info] ca_doj_missing: enriched {detail_fetches_used} new detail page(s) this run, "
            f"{len(enriched)}/{len(listing)} total enriched"
        )
        return records

    def _fetch_listing(self) -> list[dict]:
        items: list[dict] = []
        for page in range(self.max_listing_pages):
            url = self.search_url if page == 0 else f"{self.search_url}?page={page}"
            html = self.fetcher.get(url).decode("utf-8", errors="replace")
            page_items = [
                {
                    "detail_path": m.group(1),
                    "name": re.sub(r"\s+", " ", m.group(2)).strip(),
                    "dob": m.group(3).strip(),
                    "race": m.group(4).strip(),
                    "sex": m.group(5).strip(),
                }
                for m in _LISTING_ENTRY_PATTERN.finditer(html)
            ]
            if not page_items:
                break
            items.extend(page_items)
        return items

    def _fetch_detail(self, url: str) -> dict:
        text = _strip_html(self.detail_fetcher.get(url).decode("utf-8", errors="replace"))
        fields = _labeled_fields(text, _DETAIL_LABELS, extra_stops=_DETAIL_STOPS)
        city_match = _LAST_SEEN_CITY_PATTERN.search(text)
        fields["_city"] = city_match.group(1).strip() if city_match else None
        return fields

    def _to_record(self, item: dict, detail: dict | None) -> PersonRecord:
        detail = detail or {}
        case_id = detail.get("Case Number") or item["detail_path"].rsplit("/", 1)[-1]

        last_seen = detail.get("Date Last Seen") or detail.get("Missing Since")
        event_date = parse_mdy_date(last_seen)
        dob = parse_mdy_date(detail.get("Date of Birth") or item.get("dob"))
        age = _compute_age(dob, event_date)

        features = []
        for key in ("Scars/Marks/Tattoo", "Scars/Marks/Tattoos", "Jewelry", "Other Identifier"):
            if detail.get(key):
                features.append(f"{key.lower()}: {detail[key]}")
        if detail.get("Clothing"):
            features.append("clothing: " + detail["Clothing"])

        agency = detail.get("Contact Reporting Agency") or detail.get("Contact Agency")

        mapped = {
            "case_id": case_id,
            "type": "missing",
            "name": item["name"],
            "sex": normalize_sex(detail.get("Sex") or item["sex"]),
            "age_min": age,
            "age_max": age,
            "height_in_min": _parse_detail_height(detail.get("Height")),
            "height_in_max": _parse_detail_height(detail.get("Height")),
            "weight_lb_min": _parse_detail_weight(detail.get("Weight")),
            "weight_lb_max": _parse_detail_weight(detail.get("Weight")),
            "race_ethnicity": detail.get("Race") or item["race"],
            "hair_color": detail.get("Hair Color"),
            "eye_color": detail.get("Eye Color"),
            "distinctive_features": features,
            "event_date": event_date,
            "location_text": detail.get("_city"),
            "state": "CA",
            "narrative": f"Reported missing to {agency}." if agency else None,
            "source_url": BASE + item["detail_path"],
        }
        return person_record_from_mapping(mapped, self.source_name)
