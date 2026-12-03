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
    UNIDENTIFIED = "unidentified"  # found remains/person, identity unknown
    UNCLAIMED = "unclaimed"  # identity IS known, but no next-of-kin has claimed them

    # Note: UNCLAIMED is deliberately excluded from goel.match.pipeline's
    # identity-matching (see pipeline.py) — matching only makes sense
    # between MISSING and UNIDENTIFIED. An unclaimed person already has a
    # name; the open problem for them is finding next-of-kin, not identity,
    # which is a different (not-yet-built) workflow. We still store them,
    # because "found, unnamed/unclaimed people" is one database, and a
    # future next-of-kin-search feature will want this data on day one.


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
    # Known name. Normally set for MISSING and UNCLAIMED (that's the whole
    # point for both — a missing-person alert exists to publicize a name,
    # and an unclaimed person's name is already established). Normally
    # None for UNIDENTIFIED, by definition.
    name: str | None = None
    narrative: str | None = None  # free-text circumstances, as scraped
    photo_urls: list[str] = field(default_factory=list)
    source_url: str | None = None

    @property
    def key(self) -> str:
        return f"{self.source}:{self.source_case_id}"


def _enum_value(x):
    return x.value if isinstance(x, Enum) else x


def record_to_dict(r: PersonRecord) -> dict:
    """JSON-safe dict form of a PersonRecord, for DB storage/caching. Paired
    with record_from_dict below; keep the two in sync."""
    return {
        "source": r.source,
        "source_case_id": r.source_case_id,
        "record_type": _enum_value(r.record_type),
        "name": r.name,
        "narrative": r.narrative,
        "photo_urls": list(r.photo_urls),
        "source_url": r.source_url,
        "physical": {
            "sex": _enum_value(r.physical.sex),
            "age_min": r.physical.age_min,
            "age_max": r.physical.age_max,
            "height_in_min": r.physical.height_in_min,
            "height_in_max": r.physical.height_in_max,
            "weight_lb_min": r.physical.weight_lb_min,
            "weight_lb_max": r.physical.weight_lb_max,
            "race_ethnicity": r.physical.race_ethnicity,
            "hair_color": r.physical.hair_color,
            "eye_color": r.physical.eye_color,
            "distinctive_features": list(r.physical.distinctive_features),
        },
        "event": {
            "event_date": r.event.event_date.isoformat() if r.event.event_date else None,
            "event_date_is_estimate": r.event.event_date_is_estimate,
            "location_text": r.event.location_text,
            "state": r.event.state,
            "county": r.event.county,
            "lat": r.event.lat,
            "lon": r.event.lon,
        },
    }


def record_from_dict(d: dict) -> PersonRecord:
    """Inverse of record_to_dict."""
    p = d["physical"]
    e = d["event"]
    return PersonRecord(
        source=d["source"],
        source_case_id=d["source_case_id"],
        record_type=RecordType(d["record_type"]),
        name=d.get("name"),
        narrative=d.get("narrative"),
        photo_urls=list(d.get("photo_urls", [])),
        source_url=d.get("source_url"),
        physical=PhysicalDescription(
            sex=Sex(p.get("sex", "unknown")),
            age_min=p.get("age_min"),
            age_max=p.get("age_max"),
            height_in_min=p.get("height_in_min"),
            height_in_max=p.get("height_in_max"),
            weight_lb_min=p.get("weight_lb_min"),
            weight_lb_max=p.get("weight_lb_max"),
            race_ethnicity=p.get("race_ethnicity"),
            hair_color=p.get("hair_color"),
            eye_color=p.get("eye_color"),
            distinctive_features=list(p.get("distinctive_features", [])),
        ),
        event=CaseEvent(
            event_date=date.fromisoformat(e["event_date"]) if e.get("event_date") else None,
            event_date_is_estimate=e.get("event_date_is_estimate", False),
            location_text=e.get("location_text"),
            state=e.get("state"),
            county=e.get("county"),
            lat=e.get("lat"),
            lon=e.get("lon"),
        ),
    )
