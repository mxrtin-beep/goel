"""
CSV variant of JsonFileAdapter, for sources whose only *permitted* export
mechanism is "a human downloads/receives a CSV" rather than a machine-
readable API. This is the common shape for a source that gates bulk
automated access but lets anyone run a search on its public site and
export the results, or for a records custodian who agrees to send a file
directly.

Expects the same normalized columns as JsonFileAdapter's JSON shape (see
base.NORMALIZED_SHAPE_DOC): case_id, type, sex, age_min, ... CSV can only
hold strings, so this adapter does the type coercion (ints, bools, and a
'|'-separated distinctive_features list) that JSON gets for free.
"""

from __future__ import annotations

import csv
from pathlib import Path

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.schema import PersonRecord

_INT_FIELDS = (
    "age_min", "age_max",
    "height_in_min", "height_in_max",
    "weight_lb_min", "weight_lb_max",
)
_FLOAT_FIELDS = ("lat", "lon")
_LIST_FIELDS = ("distinctive_features", "photo_urls")


def _coerce_row(row: dict) -> dict:
    item = {k: (v if v != "" else None) for k, v in row.items()}
    for f in _INT_FIELDS:
        if item.get(f) is not None:
            item[f] = int(float(item[f]))
    for f in _FLOAT_FIELDS:
        if item.get(f) is not None:
            item[f] = float(item[f])
    for f in _LIST_FIELDS:
        if item.get(f):
            item[f] = [part.strip() for part in item[f].split("|") if part.strip()]
        else:
            item[f] = []
    if "event_date_is_estimate" in item:
        item["event_date_is_estimate"] = str(item["event_date_is_estimate"]).strip().lower() in (
            "1", "true", "yes", "y",
        )
    return item


class CsvFileAdapter(SourceAdapter):
    """Loads records from a local CSV file with a header row matching the
    normalized column names."""

    def __init__(self, path: str | Path, source_name: str):
        self.path = Path(path)
        self.source_name = source_name

    def load(self) -> list[PersonRecord]:
        with self.path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            rows = [_coerce_row(row) for row in reader]
        return [person_record_from_mapping(item, self.source_name) for item in rows]
