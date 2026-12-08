"""
Ingest adapter interface.

An adapter's only job is: source-specific data in, list[PersonRecord] out.

This module holds the *local-file* adapters (JSON here, CSV in
csv_file.py) — no network access. They exist for two reasons: sample/test
data, and "manual export" sources, where a human downloaded a permitted
export from a site (a saved-search export, a file a records custodian
sent) rather than a script fetching it automatically. Drop such a file in
data/manual_exports/ and goel.ingest.registry picks it up with no code
changes.

For sources that expose an actual open feed (an API meant for machine
consumption) see open_feed.py, which fetches over the network through
fetch.py's PoliteFetcher. Real page-scraping of a site whose terms haven't
been confirmed (NamUs's public site gates bulk access to "trusted external
clients" under a data-sharing agreement; Doe Network and The Charley
Project's current terms haven't been verified from this codebase) is
still deliberately not implemented anywhere in this package — see
fetch.py's ALLOWED_HOSTS for how a new source gets turned on once that's
a considered decision, not an accident.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import date
from pathlib import Path

from goel.schema import CaseEvent, PersonRecord, PhysicalDescription, RecordType, Sex


class SourceAdapter(ABC):
    source_name: str

    @abstractmethod
    def load(self) -> list[PersonRecord]:
        ...


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    # Socrata-style sources send a full timestamp ("2026-08-25T00:00:00.000")
    # even for date-only fields; date.fromisoformat only accepts "YYYY-MM-DD",
    # so take just that prefix.
    return date.fromisoformat(value[:10])


#: The normalized mapping shape every adapter in this package converts
#: source-specific data into before building a PersonRecord. JSON, CSV, and
#: open-feed adapters all funnel through `person_record_from_mapping` so
#: this shape only needs to be documented once.
NORMALIZED_SHAPE_DOC = """
    {
      "case_id": "UP12345",
      "type": "unidentified",
      "name": null,
      "sex": "male",
      "age_min": 25, "age_max": 35,
      "height_in_min": 68, "height_in_max": 71,
      "weight_lb_min": 150, "weight_lb_max": 170,
      "race_ethnicity": "White",
      "hair_color": "brown", "eye_color": "blue",
      "distinctive_features": ["tattoo: eagle, left forearm"],
      "event_date": "1995-06-12", "event_date_is_estimate": true,
      "location_text": "I-40 rest area near Amarillo, TX",
      "state": "TX", "county": "Potter",
      "narrative": "Found deceased at rest stop...",
      "photo_urls": [],
      "source_url": "https://example.org/case/UP12345"
    }
"""


def person_record_from_mapping(item: dict, source_name: str) -> PersonRecord:
    """Build a PersonRecord from one item in the normalized shape documented
    in NORMALIZED_SHAPE_DOC. Shared by every adapter in this package
    (JSON, CSV, open-feed) so the mapping logic — and its defaults for
    missing fields — lives in exactly one place."""
    physical = PhysicalDescription(
        sex=Sex(item.get("sex") or "unknown"),
        age_min=item.get("age_min"),
        age_max=item.get("age_max"),
        height_in_min=item.get("height_in_min"),
        height_in_max=item.get("height_in_max"),
        weight_lb_min=item.get("weight_lb_min"),
        weight_lb_max=item.get("weight_lb_max"),
        race_ethnicity=item.get("race_ethnicity") or None,
        hair_color=item.get("hair_color") or None,
        eye_color=item.get("eye_color") or None,
        distinctive_features=item.get("distinctive_features") or [],
    )
    event = CaseEvent(
        event_date=_parse_date(item.get("event_date")),
        event_date_is_estimate=bool(item.get("event_date_is_estimate", False)),
        location_text=item.get("location_text") or None,
        state=item.get("state") or None,
        county=item.get("county") or None,
        lat=item.get("lat"),
        lon=item.get("lon"),
    )
    return PersonRecord(
        source=source_name,
        source_case_id=item["case_id"],
        record_type=RecordType(item["type"]),
        physical=physical,
        event=event,
        name=item.get("name") or None,
        narrative=item.get("narrative") or None,
        photo_urls=item.get("photo_urls") or [],
        source_url=item.get("source_url") or None,
    )


class JsonFileAdapter(SourceAdapter):
    """
    Loads records from a local JSON file: a top-level array of items in the
    normalized shape documented in NORMALIZED_SHAPE_DOC (module-level,
    above). This is the format any future real scraper should normalize
    into.
    """

    def __init__(self, path: str | Path, source_name: str):
        self.path = Path(path)
        self.source_name = source_name

    def load(self) -> list[PersonRecord]:
        raw = json.loads(self.path.read_text())
        return [person_record_from_mapping(item, self.source_name) for item in raw]
