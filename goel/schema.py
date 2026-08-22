"""
Normalized record schema.

Every source (NamUs, Doe Network, missingkids.org, ...) has its own quirky
format. The whole point of an ingest adapter is to map source-specific data
into these two dataclasses so the matcher never has to know where a record
came from.

Fields are deliberately Optional almost everywhere: real-world records are
missing most fields most of the time, and the matcher has to degrade
gracefully rather than crash or silently skip records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum


class Sex(str, Enum):
    MALE = "male"
    FEMALE = "female"
    UNKNOWN = "unknown"


class RecordType(str, Enum):
    MISSING = "missing"
    UNIDENTIFIED = "unidentified"


@dataclass
class PhysicalDescription:
    sex: Sex = Sex.UNKNOWN
    age_min: int | None = None
    age_max: int | None = None
    height_in_min: int | None = None  # inches
    height_in_max: int | None = None
    weight_lb_min: int | None = None
    weight_lb_max: int | None = None
    race_ethnicity: str | None = None  # kept as free text; source taxonomies differ a lot
    hair_color: str | None = None
    eye_color: str | None = None
    distinctive_features: list[str] = field(default_factory=list)  # scars, tattoos, marks


@dataclass
class CaseEvent:
    """Where/when the person went missing, or where/when remains were found."""
    event_date: date | None = None
    event_date_is_estimate: bool = False
    location_text: str | None = None  # "Interstate 40 rest stop, near Amarillo, TX"
    state: str | None = None
    county: str | None = None
    lat: float | None = None
    lon: float | None = None


@dataclass
class PersonRecord:
    source: str  # "namus", "doenetwork", "missingkids"
    source_case_id: str  # ID as used by the source, for traceability/dedup
    record_type: RecordType
    physical: PhysicalDescription
    event: CaseEvent
    narrative: str | None = None  # free-text circumstances, as scraped
    photo_urls: list[str] = field(default_factory=list)
    source_url: str | None = None

    @property
    def key(self) -> str:
        return f"{self.source}:{self.source_case_id}"
