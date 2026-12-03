"""
Oregon Missing Persons adapter, from the state's Socrata open-data portal
("Missing Person View (updated)", data.oregon.gov, resource id
8dwn-u8av) — discovered and verified with a real fetch on 2026-11-30
(via Socrata's public cross-portal catalog search, then a direct request
to the dataset itself; see tests/test_oregon.py for the captured shape).

Three things this dataset does that need real code, not a field_map:

1. No case/record id at all — just name, county, dates, and a physical
   description. We derive a stable id from the fields that together
   identify one row (name + county + date_last_contact + agency), so
   re-ingesting the same row dedups correctly. If the state ever
   corrects a typo in one of those fields, this will look like a new
   case rather than an update to an old one — a known limitation of not
   having a real id to key on.
2. Two different ages are given — age when last seen
   (date_last_contact_age) and age today, projected forward
   (current_age) — because a missing-person case can stay open for
   decades. We use the span between them as the age range: true age at
   any future recovery has to fall somewhere in that span, so a wider
   honest range beats guessing which single number is "right."
3. `date_last_contact` uses "01/01/1970" as a few records' placeholder
   for "no real date on file" (the Unix epoch, a classic sentinel
   value) — we treat that exact value as no date at all rather than a
   real 1970 disappearance.

This is a MISSING persons source — the other half of what Goel's
matching needs; see goel/ingest/cook_county.py for the UNIDENTIFIED side
it's meant to be compared against. They don't need to be from the same
state: the matching pipeline already scores location as one factor among
several, not a hard filter, since a person can go missing in one place
and be found in another.
"""

from __future__ import annotations

import hashlib

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.ingest.fetch import PoliteFetcher
from goel.ingest.socrata import fetch_all_rows
from goel.ingest.text_parse import normalize_sex, parse_feet_inches, parse_mdy_date
from goel.schema import PersonRecord

URL = "https://data.oregon.gov/resource/8dwn-u8av.json"

_SENTINEL_EPOCH_DATE = "1970-01-01"


def _derive_case_id(item: dict) -> str:
    key = "|".join(
        (
            (item.get("name") or "").strip(),
            (item.get("county") or "").strip(),
            (item.get("date_last_contact") or "").strip(),
            (item.get("agencyname") or "").strip(),
        )
    )
    digest = hashlib.sha256(key.encode()).hexdigest()[:12]
    return f"OR-{digest}"


def _parse_age_span(current_age: str | None, age_at_contact: str | None) -> tuple[int | None, int | None]:
    values = []
    for raw in (current_age, age_at_contact):
        if raw and raw.strip().isdigit():
            values.append(int(raw.strip()))
    if not values:
        return None, None
    return min(values), max(values)


def _parse_event_date(value: str | None) -> str | None:
    iso = parse_mdy_date(value)
    if iso == _SENTINEL_EPOCH_DATE:
        return None
    return iso


class OregonMissingPersonsAdapter(SourceAdapter):
    source_name = "oregon_missing_persons"

    def __init__(self, fetcher: PoliteFetcher | None = None, url: str = URL):
        self.fetcher = fetcher or PoliteFetcher()
        self.url = url

    def load(self) -> list[PersonRecord]:
        raw_items = fetch_all_rows(self.fetcher, self.url)
        records = []
        for item in raw_items:
            try:
                records.append(self._to_record(item))
            except (KeyError, ValueError) as e:
                print(f"[warn] oregon_missing_persons: skipping a record: {e}")
        return records

    def _to_record(self, item: dict) -> PersonRecord:
        age_min, age_max = _parse_age_span(item.get("current_age"), item.get("date_last_contact_age"))

        mapped = {
            "case_id": _derive_case_id(item),
            "type": "missing",
            "name": (item.get("name") or "").strip() or None,
            "sex": normalize_sex(item.get("sex")),
            "age_min": age_min,
            "age_max": age_max,
            "height_in_min": parse_feet_inches(item.get("height")),
            "height_in_max": parse_feet_inches(item.get("height")),
            "weight_lb_min": int(item["weight"]) if (item.get("weight") or "").strip().isdigit() else None,
            "weight_lb_max": int(item["weight"]) if (item.get("weight") or "").strip().isdigit() else None,
            "race_ethnicity": item.get("race"),
            "hair_color": item.get("hair"),
            "eye_color": item.get("eye"),
            "event_date": _parse_event_date(item.get("date_last_contact")),
            "state": "OR",
            "county": (item.get("county") or "").strip() or None,
            "narrative": (
                f"Reported missing to {item['agencyname'].strip()}." if item.get("agencyname") else None
            ),
            "source_url": "https://data.oregon.gov/Public-Safety/Missing-Person-View-updated-/8dwn-u8av",
        }
        return person_record_from_mapping(mapped, self.source_name)
