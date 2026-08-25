"""
Generic adapter for sources that publish an actual open feed — a JSON API
meant for machine consumption (e.g. a Socrata/CKAN open-data endpoint), as
opposed to an HTML page meant for a browser. This is the adapter shape any
*permitted* live source should use: point it at a URL and a field map, get
PersonRecords out.

Deliberately not included: an HTML page-scraper. Parsing markup meant for
a browser is far more fragile (breaks silently on redesigns) and far more
ToS-sensitive than calling an endpoint a site published for API use. If a
source is only reachable that way, that's its own separate, deliberate
decision — see goel/ingest/fetch.py's ALLOWED_HOSTS and this project's
README for the checklist.

Every request goes through fetch.PoliteFetcher, so a host not present in
ALLOWED_HOSTS (with a written reason) simply won't be fetched.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from goel.ingest.base import SourceAdapter, person_record_from_mapping
from goel.ingest.fetch import PoliteFetcher
from goel.schema import PersonRecord, RecordType


def _dig(obj: dict, dot_path: str):
    """Look up a possibly-nested key, e.g. dot_path='location.state'."""
    cur = obj
    for part in dot_path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


@dataclass
class OpenFeedAdapter(SourceAdapter):
    """
    Fetches JSON from `url` and maps each item to the normalized shape via
    `field_map` (normalized field name -> dot-path key in the source's
    JSON) before handing off to person_record_from_mapping.

    `list_path`: dot-path to the array of case items if the response isn't
    a bare top-level array (e.g. Socrata endpoints usually *are* a bare
    array; some APIs wrap it as {"results": [...]}) — set list_path
    accordingly, e.g. "results".

    `record_type` / `constants`: fields that are the same for every item
    from this source (most open feeds cover only missing OR only
    unidentified/unclaimed cases, and many don't repeat the source name
    per-item) rather than being present per-item in the JSON.
    """

    source_name: str
    url: str
    record_type: RecordType
    field_map: dict[str, str]
    fetcher: PoliteFetcher = field(default_factory=PoliteFetcher)
    list_path: str | None = None
    constants: dict = field(default_factory=dict)

    def __post_init__(self):
        if "case_id" not in self.field_map:
            raise ValueError(
                f"field_map for source {self.source_name!r} must include a 'case_id' "
                "entry — it's the key PersonRecord dedup relies on."
            )

    def load(self) -> list[PersonRecord]:
        body = self.fetcher.get(self.url)
        payload = json.loads(body)
        items = _dig(payload, self.list_path) if self.list_path else payload
        if not isinstance(items, list):
            raise ValueError(
                f"expected a JSON array at list_path={self.list_path!r} for {self.url!r}, "
                f"got {type(items).__name__}"
            )

        records = []
        for raw in items:
            mapped = {"type": self.record_type.value, **self.constants}
            for normalized_field, source_path in self.field_map.items():
                mapped[normalized_field] = _dig(raw, source_path)
            records.append(person_record_from_mapping(mapped, self.source_name))
        return records
