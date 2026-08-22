"""
Ingest adapter interface.

An adapter's only job is: source-specific data in, list[PersonRecord] out.

IMPORTANT: real scraping of NamUs / Doe Network / missingkids.org is not
implemented here on purpose. Each of those sites has its own terms of use
and NamUs in particular gates bulk access — that needs a deliberate,
separate decision (official data-sharing request, permitted export, rate
limits, attribution) before writing a scraper. These adapters read local
JSON files shaped like what a real scraper would eventually produce, so the
rest of the pipeline can be built and tested against realistic data now.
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
    return date.fromisoformat(value)


class JsonFileAdapter(SourceAdapter):
    """
    Loads records from a local JSON file matching this shape:

        [
          {
            "case_id": "UP12345",
            "type": "unidentified",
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
          },
          ...
        ]

    This is the format any future real scraper should normalize into.
    """

    def __init__(self, path: str | Path, source_name: str):
        self.path = Path(path)
        self.source_name = source_name

    def load(self) -> list[PersonRecord]:
        raw = json.loads(self.path.read_text())
        records = []
        for item in raw:
            physical = PhysicalDescription(
                sex=Sex(item.get("sex", "unknown")),
                age_min=item.get("age_min"),
                age_max=item.get("age_max"),
                height_in_min=item.get("height_in_min"),
                height_in_max=item.get("height_in_max"),
                weight_lb_min=item.get("weight_lb_min"),
                weight_lb_max=item.get("weight_lb_max"),
                race_ethnicity=item.get("race_ethnicity"),
                hair_color=item.get("hair_color"),
                eye_color=item.get("eye_color"),
                distinctive_features=item.get("distinctive_features", []),
            )
            event = CaseEvent(
                event_date=_parse_date(item.get("event_date")),
                event_date_is_estimate=item.get("event_date_is_estimate", False),
                location_text=item.get("location_text"),
                state=item.get("state"),
                county=item.get("county"),
                lat=item.get("lat"),
                lon=item.get("lon"),
            )
            records.append(
                PersonRecord(
                    source=self.source_name,
                    source_case_id=item["case_id"],
                    record_type=RecordType(item["type"]),
                    physical=physical,
                    event=event,
                    narrative=item.get("narrative"),
                    photo_urls=item.get("photo_urls", []),
                    source_url=item.get("source_url"),
                )
            )
        return records
