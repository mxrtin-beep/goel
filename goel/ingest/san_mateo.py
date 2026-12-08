"""
San Mateo County (CA) Coroner's "Unidentified Persons" adapter
(www.smcgov.org).

Found the same way as sacramento.py and orange_county.py: CA DOJ's own
"Featured Unidentified Persons" page only carries 7 curated cases
statewide, so individual county coroners' own full lists are where the
real volume is. San Mateo publishes two listing pages (John Doe, Jane
Doe), each linking to one detail page per case — 26 cases total as of
2026-12-03 (23 John Does, 3 Jane Does). Same deliberate exception to
goel/ingest/open_feed.py's "no page-scraping" default as those two
adapters: official county government content published for exactly this
project's purpose, and this host's robots.txt (checked 2026-12-03)
explicitly states "Crawl-delay: 10" and doesn't disallow /coroner/*.

Unlike orange_county.py, each case here has exactly one stable detail
URL (no old/new path-prefix duplication), so the case id is just the
URL's own slug — no content-based dedup is needed.

Two format quirks this adapter works around, both seen on real pages:

1. The sex label is "Gender:" on some cases and "Sex:" on others, and
   the field-list header itself varies ("Description of Remains:" vs
   "Notable Characteristics Based Upon a Forensic Anthropological
   Survey:") — field matching is case-insensitive and either header is
   accepted as the start of the real content.
2. Height, weight, age and date-of-death values are often prose, not
   clean numbers ("Approximately 5' 8"", "~170 lbs.", "33-42 years",
   "Estimated date of death between 3-5 years of date found") — each is
   parsed defensively, falling back to None/an estimate flag rather than
   guessing when the text doesn't reduce to one number.
"""

from __future__ import annotations

import re

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.ingest.fetch import PoliteFetcher
from goel.ingest.text_parse import normalize_sex, parse_feet_inches, parse_mdy_date
from goel.schema import PersonRecord

BASE = "https://www.smcgov.org"
LISTING_URLS = {
    "john-doe": f"{BASE}/coroner/john-doe",
    "jane-doe": f"{BASE}/coroner/jane-doe",
}
SMC_MIN_DELAY_SECONDS = 10.0  # this host's own stated Crawl-delay

_DETAIL_LINK_PATTERN = re.compile(r'href="(/coroner/(?:john|jane)-doe-[\w-]+)(?:#[^"]*)?"')

_CONTENT_END_MARKER = "If you have information regarding the identification"

# Content start is anchored on the first "Gender:"/"Sex:" match itself,
# not on a preceding header phrase — a real 2026-12-03 case
# (jane-doe-13-01-13-00116) has no header at all ("Description of
# Remains:" and the "Notable Characteristics..." variant are both
# present on other cases, but optional), so the fields just follow the
# narrative directly on some pages.
_SEX_LABEL_PATTERN = re.compile(r"(?:Gender|Sex)\s*:", re.IGNORECASE)

_LABELS = [
    "Gender", "Sex", "Age", "Dead", "Height", "Ancestry", "Hair", "Eyes", "Weight",
    "Clothing", "Jewelry", "Distinguishing marks or tattoos", "Dental", "Fingerprints",
    "Anthropology", "CHP", "COD", "Manner", "Date of Death",
]

# Sub-fields seen on real pages that this adapter doesn't need the value
# of, but that still have to be recognized as a field boundary — without
# them, the field before gets whatever text follows swallowed into its
# value (e.g. "Gender: Male LKA: Dead ~2 years" misread as a sex of
# "Male LKA: Dead ~2 years", which failed to normalize at all on a real
# 2026-12-03 case).
_EXTRA_STOPS = ["LKA", "MUPS Entry", "SMSO", "DNA to DOJ", "Brisbane PD"]


def _strip_html(html: str) -> str:
    text = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    text = re.sub(r"<script.*?</script>", "", text, flags=re.DOTALL)
    text = re.sub(r"<style.*?</style>", "", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&#039;", "'").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text)


def _labeled_fields_ci(text: str, labels: list[str], extra_stops: list[str] = ()) -> dict[str, str]:
    """Same approach as orange_county.py's _labeled_fields_ci — this
    source's own labels aren't consistently capitalized either.
    `extra_stops` bound a field's value without being captured as a
    field themselves (see _EXTRA_STOPS above)."""
    alt = "|".join(re.escape(l) for l in labels)
    stop_clause = f"(?:{alt})\\s*:"
    if extra_stops:
        stop_clause = f"(?:{stop_clause}|{'|'.join(re.escape(s) for s in extra_stops)}\\s*:)"
    pattern = re.compile(rf"({alt})\s*:\s*(.*?)(?=\s*{stop_clause}|\s*$)", re.IGNORECASE)
    out: dict[str, str] = {}
    for m in pattern.finditer(text):
        value = m.group(2).strip()
        if value:
            out[m.group(1).upper()] = value
    return out


def _none_if_blank(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().rstrip(".")
    if value.lower() in ("unknown", "none", "undetermined", "none obtained"):
        return None
    return value


def _parse_age(value: str | None) -> tuple[int | None, int | None]:
    """"Adult" -> (None, None) — a life-stage label, not an estimate;
    "33-42 years" / "Approximately 33-42 years" -> (33, 42); "25-45
    years old" -> (25, 45); a single "~45" -> (45, 45)."""
    value = _none_if_blank(value)
    if not value:
        return None, None
    m = re.search(r"(\d+)\s*-\s*(\d+)", value)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"\d+", value)
    if m:
        age = int(m.group())
        return age, age
    return None, None


def _parse_height(value: str | None) -> int | None:
    value = _none_if_blank(value)
    if not value:
        return None
    # "Approximately 5' 8""/"5'8\"" -> parse_feet_inches; strip any
    # leading qualifier word first since it isn't part of the measurement.
    value = re.sub(r"^(?:Approximately|About)\s+", "", value, flags=re.IGNORECASE)
    height = parse_feet_inches(value)
    if height is not None:
        return height
    # A few cases (newborns/infants) give height as plain inches with no
    # feet mark at all, e.g. "21 inches" — parse_feet_inches requires a
    # "'" so it returns None for these; handle them directly instead.
    m = re.match(r"\s*(\d+)\s*(?:inches|in\.?)\b", value, re.IGNORECASE)
    return int(m.group(1)) if m else None


def _parse_weight(value: str | None) -> int | None:
    """Almost always pounds ("~170 lbs."), but at least one real case
    (a newborn, john-doe-23-case-81-1015) gives weight in grams instead
    ("3350 grams" — misread as 3350 lbs without this check, a physically
    impossible weight for a person of any age)."""
    value = _none_if_blank(value)
    if not value:
        return None
    m = re.search(r"\d+", value)
    if not m:
        return None
    number = int(m.group())
    if re.search(r"\bgrams?\b", value, re.IGNORECASE):
        return round(number / 453.592)
    return number


def _parse_found_date(narrative: str) -> tuple[str | None, bool]:
    """These detail pages open with "On <date>, ..." describing when the
    remains were found — not the date of death, so always flagged as an
    estimate. Most of the real "Date of Death" field values are prose
    estimates relative to the found date (see module docstring), not a
    usable second date, so this is the only date source worth parsing."""
    m = re.search(r"On\s+(\d{1,2}/\d{1,2}/\d{2,4}|[A-Za-z]+ \d{1,2},? \d{4})", narrative)
    if not m:
        return None, True
    raw = m.group(1)
    iso = parse_mdy_date(raw)
    if iso:
        return iso, True
    try:
        import datetime

        m2 = re.match(r"([A-Za-z]+) (\d{1,2}),? (\d{4})", raw)
        if m2:
            d = datetime.datetime.strptime(f"{m2.group(1)} {m2.group(2)} {m2.group(3)}", "%B %d %Y").date()
            return d.isoformat(), True
    except ValueError:
        pass
    return None, True


class SanMateoUnidentifiedAdapter(SourceAdapter):
    source_name = "san_mateo_unidentified"

    def __init__(self, fetcher: PoliteFetcher | None = None, listing_urls: dict[str, str] = LISTING_URLS):
        self.fetcher = fetcher or PoliteFetcher(min_delay_seconds=SMC_MIN_DELAY_SECONDS)
        self.listing_urls = listing_urls

    def load(self) -> list[PersonRecord]:
        detail_paths: list[str] = []
        seen_paths = set()
        for listing_url in self.listing_urls.values():
            html = self.fetcher.get(listing_url).decode("utf-8", errors="replace")
            for m in _DETAIL_LINK_PATTERN.finditer(html):
                path = m.group(1)
                if path not in seen_paths:
                    seen_paths.add(path)
                    detail_paths.append(path)

        records = []
        for path in detail_paths:
            url = BASE + path
            try:
                records.append(self._fetch_and_parse(url))
            except (KeyError, ValueError) as e:
                print(f"[warn] san_mateo_unidentified: skipping {url}: {e}")
        return records

    def _fetch_and_parse(self, url: str) -> PersonRecord:
        html = self.fetcher.get(url).decode("utf-8", errors="replace")
        text = _strip_html(html)

        sex_match = _SEX_LABEL_PATTERN.search(text)
        start = sex_match.start() if sex_match else -1
        end = text.find(_CONTENT_END_MARKER)
        fields_block = text[start:end] if start != -1 and end != -1 else ""
        fields = _labeled_fields_ci(fields_block, _LABELS, extra_stops=_EXTRA_STOPS)

        # The narrative (what led to the remains being found) is
        # everything between the page's own case heading and the first
        # labeled field.
        case_id = url.rsplit("/", 1)[-1]
        narrative_start = text.find("Coroner Unidentified Persons")
        narrative = text[narrative_start:start].strip() if start != -1 else ""
        found_date, is_estimate = _parse_found_date(narrative) if narrative else (None, True)

        age_min, age_max = _parse_age(fields.get("AGE"))
        height = _parse_height(fields.get("HEIGHT"))
        weight = _parse_weight(fields.get("WEIGHT"))

        features = []
        for key in ("CLOTHING", "JEWELRY", "DISTINGUISHING MARKS OR TATTOOS"):
            value = _none_if_blank(fields.get(key))
            if value:
                features.append(f"{key.lower()}: {value}")

        mapped = {
            "case_id": case_id,
            "type": "unidentified",
            "sex": normalize_sex(fields.get("GENDER") or fields.get("SEX")),
            "age_min": age_min,
            "age_max": age_max,
            "height_in_min": height,
            "height_in_max": height,
            "weight_lb_min": weight,
            "weight_lb_max": weight,
            "race_ethnicity": _none_if_blank(fields.get("ANCESTRY")),
            "hair_color": _none_if_blank(fields.get("HAIR")),
            "eye_color": _none_if_blank(fields.get("EYES")),
            "distinctive_features": features,
            "event_date": found_date,
            "event_date_is_estimate": is_estimate,
            "narrative": narrative[:2000] if narrative else None,
            "state": "CA",
            "county": "San Mateo County",
            "source_url": url,
        }
        return person_record_from_mapping(mapped, self.source_name)
