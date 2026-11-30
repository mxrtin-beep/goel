"""
Cook County (IL) Medical Examiner adapter — Unidentified Persons, from the
county's Socrata open-data portal.

Not a declarative OpenFeedAdapter entry: a real fetch on 2026-11-30
(pasted in by hand, not guessed) showed this dataset packs several facts
into free-text blobs rather than one clean field each — `age_range` is a
string like "45-60", and height/hair/weight/property all arrive crammed
into one `description` field shaped like:

    "Hair: Brown           Weight: n/a         Height: 5'4-6'0 \
     Property: cell phone, cell phone charger, two lighters."

Actual parsing like that belongs in code with tests, not a field_map
entry someone has to get exactly right, so this is a dedicated adapter
rather than a generic-adapter config entry.

Confirmed real sample response (2026-11-30), kept verbatim as a test
fixture in tests/test_cook_county.py:

    [{"case_number":"ME2026-04554","date_found":"2026-08-25T00:00:00.000",
      "sex":"Male","race":"Hisapnic or Asian","age_range":"45-60",
      "location_details":"Skeletonized remains found in an overgrown
      abandoned lot that used to be storage units",
      "description":"Hair: Brown           Weight: n/a
      Height: 5'4-6'0                           Property: cell phone,
      cell phone charger, two lighters.",
      "clothing":"Leather black jacket, brand: IZOD. ...",
      "property":"Cell phone, cell phone charger, two lighters."}]

("Hisapnic" is the source's own typo in `race` — kept as-is, since
correcting a government case record's wording isn't this project's call
to make.)
"""

from __future__ import annotations

import json
import re

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.ingest.fetch import PoliteFetcher
from goel.schema import PersonRecord

URL = "https://datacatalog.cookcountyil.gov/resource/y8dh-5w5c.json"

_DESC_PATTERN = re.compile(r"(\w+):\s*(.*?)(?=\s{2,}\w+:|\s*$)", re.DOTALL)


def _parse_description_blob(text: str | None) -> dict[str, str]:
    if not text:
        return {}
    return {m.group(1).strip().lower(): m.group(2).strip() for m in _DESC_PATTERN.finditer(text)}


def _parse_int_range(value: str | None) -> tuple[int | None, int | None]:
    """'45-60' -> (45, 60); '50' -> (50, 50); blank/unparseable -> (None, None)."""
    if not value:
        return None, None
    value = value.strip()
    if "-" in value:
        lo, hi = value.split("-", 1)
        try:
            return int(lo.strip()), int(hi.strip())
        except ValueError:
            return None, None
    try:
        n = int(value)
        return n, n
    except ValueError:
        return None, None


def _parse_feet_inches(token: str | None) -> int | None:
    """"5'4" -> 64 (inches)."""
    if not token:
        return None
    m = re.match(r"\s*(\d+)\s*'\s*(\d+)", token)
    if not m:
        return None
    feet, inches = int(m.group(1)), int(m.group(2))
    return feet * 12 + inches


def _parse_height_range(value: str | None) -> tuple[int | None, int | None]:
    """"5'4-6'0" -> (64, 72) inches; a bare height repeats as both bounds."""
    if not value or value.strip().lower() in ("n/a", "unknown", ""):
        return None, None
    value = value.strip()
    if "-" in value:
        lo, hi = value.split("-", 1)
        return _parse_feet_inches(lo), _parse_feet_inches(hi)
    h = _parse_feet_inches(value)
    return h, h


def _parse_weight(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip().lower()
    if value in ("n/a", "unknown", ""):
        return None
    m = re.match(r"(\d+)", value)
    return int(m.group(1)) if m else None


def _split_clothing(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(".") if part.strip()]


def _normalize_sex(value: str | None) -> str:
    """Map the source's sex spellings to our enum, defaulting anything
    unrecognized (e.g. "Unk", a typo, a future new abbreviation) to
    "unknown" rather than raising — one ambiguous field shouldn't abort
    an entire day's ingestion for every other case in the batch."""
    if not value:
        return "unknown"
    return {"m": "male", "male": "male", "f": "female", "female": "female"}.get(
        value.strip().lower(), "unknown"
    )


class CookCountyUnidentifiedAdapter(SourceAdapter):
    source_name = "cook_county_me_unidentified"

    def __init__(self, fetcher: PoliteFetcher | None = None, url: str = URL):
        self.fetcher = fetcher or PoliteFetcher()
        self.url = url

    def load(self) -> list[PersonRecord]:
        body = self.fetcher.get(self.url)
        raw_items = json.loads(body)
        records = []
        for item in raw_items:
            try:
                records.append(self._to_record(item))
            except (KeyError, ValueError) as e:
                # One malformed case shouldn't block every other case in
                # the batch — skip it and say so, rather than losing the
                # whole day's ingestion over one bad record.
                print(
                    f"[warn] cook_county_me_unidentified: skipping "
                    f"{item.get('case_number', '<no case_number>')!r}: {e}"
                )
        return records


    def _to_record(self, item: dict) -> PersonRecord:
        age_min, age_max = _parse_int_range(item.get("age_range"))
        desc = _parse_description_blob(item.get("description"))
        height_min, height_max = _parse_height_range(desc.get("height"))
        weight = _parse_weight(desc.get("weight"))

        features = _split_clothing(item.get("clothing"))
        if item.get("property"):
            features.append("property: " + item["property"].strip())

        mapped = {
            "case_id": item["case_number"],
            "type": "unidentified",
            "sex": _normalize_sex(item.get("sex")),
            "age_min": age_min,
            "age_max": age_max,
            "height_in_min": height_min,
            "height_in_max": height_max,
            "weight_lb_min": weight,
            "weight_lb_max": weight,
            "race_ethnicity": item.get("race"),
            "hair_color": desc.get("hair"),
            "distinctive_features": features,
            "event_date": item.get("date_found"),
            "narrative": item.get("location_details"),
            "state": "IL",
            "county": "Cook",
            "source_url": (
                "https://datacatalog.cookcountyil.gov/Health-Human-Services/"
                "Medical-Examiner-Unidentified-Persons/y8dh-5w5c"
            ),
        }
        return person_record_from_mapping(mapped, self.source_name)
