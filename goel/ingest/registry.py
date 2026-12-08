"""
Builds the list of configured ingest adapters from two places, so adding
an already-permitted source is a config/file change, not a code change:

1. Any *.json / *.csv file dropped in the manual-exports directory
   (default data/manual_exports/) — a human-obtained export from a source
   that doesn't offer (or hasn't yet granted) a machine API. Source name
   is the filename stem.
2. config/sources.json's "sources" list — declarative OpenFeedAdapter
   entries for sources with an actual machine-readable feed. An entry
   also needs its host added to fetch.ALLOWED_HOSTS before it can
   actually be fetched (see that module); registry.py builds the adapter
   either way and lets the HostNotAllowed error surface at ingestion time
   with a clear message, rather than silently skipping it here.

Entries with "enabled": false are skipped and reported back separately, so
`goel status` / the daily job can say what exists but isn't running,
rather than that being invisible.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from goel.ingest.base import JsonFileAdapter, SourceAdapter
from goel.ingest.ca_doj import CaliforniaMissingPersonsAdapter, CaliforniaUnidentifiedAdapter
from goel.ingest.cook_county import CookCountyUnidentifiedAdapter
from goel.ingest.csv_file import CsvFileAdapter
from goel.ingest.fetch import PoliteFetcher
from goel.ingest.open_feed import OpenFeedAdapter
from goel.ingest.orange_county import OrangeCountyUnidentifiedAdapter
from goel.ingest.oregon import OregonMissingPersonsAdapter
from goel.ingest.sacramento import SacramentoUnidentifiedAdapter
from goel.ingest.san_mateo import SanMateoUnidentifiedAdapter
from goel.schema import RecordType

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "sources.json"

_KIND_BUILDERS = {}  # populated below, after the adapter classes are available


def _build_open_feed_json(entry: dict, fetcher: PoliteFetcher) -> OpenFeedAdapter:
    return OpenFeedAdapter(
        source_name=entry["name"],
        url=entry["url"],
        record_type=RecordType(entry["record_type"]),
        field_map=entry["field_map"],
        fetcher=fetcher,
        list_path=entry.get("list_path"),
        constants=entry.get("constants", {}),
    )


def _build_cook_county_unidentified(entry: dict, fetcher: PoliteFetcher) -> CookCountyUnidentifiedAdapter:
    kwargs = {"fetcher": fetcher}
    if entry.get("url"):
        kwargs["url"] = entry["url"]
    return CookCountyUnidentifiedAdapter(**kwargs)


def _build_oregon_missing_persons(entry: dict, fetcher: PoliteFetcher) -> OregonMissingPersonsAdapter:
    kwargs = {"fetcher": fetcher}
    if entry.get("url"):
        kwargs["url"] = entry["url"]
    return OregonMissingPersonsAdapter(**kwargs)


def _build_ca_doj_unidentified(entry: dict, fetcher: PoliteFetcher) -> CaliforniaUnidentifiedAdapter:
    # Deliberately NOT passing the shared `fetcher` through: this host
    # needs its own 10-second crawl-delay (see ca_doj.py), slower than
    # the project-wide 5-second default the shared fetcher uses for the
    # other (JSON API) sources.
    return CaliforniaUnidentifiedAdapter()


def _build_ca_doj_missing(entry: dict, fetcher: PoliteFetcher) -> CaliforniaMissingPersonsAdapter:
    kwargs = {}
    if "max_detail_fetches_per_run" in entry:
        kwargs["max_detail_fetches"] = entry["max_detail_fetches_per_run"]
    return CaliforniaMissingPersonsAdapter(**kwargs)


def _build_sacramento_unidentified(entry: dict, fetcher: PoliteFetcher) -> SacramentoUnidentifiedAdapter:
    return SacramentoUnidentifiedAdapter()


def _build_orange_county_unidentified(entry: dict, fetcher: PoliteFetcher) -> OrangeCountyUnidentifiedAdapter:
    return OrangeCountyUnidentifiedAdapter()


def _build_san_mateo_unidentified(entry: dict, fetcher: PoliteFetcher) -> SanMateoUnidentifiedAdapter:
    return SanMateoUnidentifiedAdapter()


_KIND_BUILDERS["open_feed_json"] = _build_open_feed_json
_KIND_BUILDERS["cook_county_me_unidentified"] = _build_cook_county_unidentified
_KIND_BUILDERS["oregon_missing_persons"] = _build_oregon_missing_persons
_KIND_BUILDERS["ca_doj_unidentified"] = _build_ca_doj_unidentified
_KIND_BUILDERS["ca_doj_missing"] = _build_ca_doj_missing
_KIND_BUILDERS["sacramento_unidentified"] = _build_sacramento_unidentified
_KIND_BUILDERS["orange_county_unidentified"] = _build_orange_county_unidentified
_KIND_BUILDERS["san_mateo_unidentified"] = _build_san_mateo_unidentified


@dataclass
class RegistryResult:
    adapters: list[SourceAdapter]
    skipped: list[tuple[str, str]]  # (name, reason) for disabled/unbuildable entries


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> dict:
    path = Path(path)
    if not path.exists():
        return {"manual_exports_dir": "data/manual_exports", "sources": []}
    return json.loads(path.read_text())


def _manual_export_adapters(manual_exports_dir: Path) -> list[SourceAdapter]:
    adapters: list[SourceAdapter] = []
    if not manual_exports_dir.is_dir():
        return adapters
    for path in sorted(manual_exports_dir.iterdir()):
        if path.suffix == ".json":
            adapters.append(JsonFileAdapter(path, source_name=path.stem))
        elif path.suffix == ".csv":
            adapters.append(CsvFileAdapter(path, source_name=path.stem))
    return adapters


def build_adapters(
    config: dict | None = None,
    base_dir: str | Path = ".",
    fetcher: PoliteFetcher | None = None,
) -> RegistryResult:
    config = config if config is not None else load_config()
    base_dir = Path(base_dir)
    fetcher = fetcher or PoliteFetcher()

    adapters: list[SourceAdapter] = []
    skipped: list[tuple[str, str]] = []

    manual_dir = base_dir / config.get("manual_exports_dir", "data/manual_exports")
    adapters.extend(_manual_export_adapters(manual_dir))

    for entry in config.get("sources", []):
        name = entry.get("name", "<unnamed>")
        if not entry.get("enabled", False):
            skipped.append((name, entry.get("notes", "disabled in config/sources.json")))
            continue
        builder = _KIND_BUILDERS.get(entry.get("kind"))
        if builder is None:
            skipped.append((name, f"unknown kind {entry.get('kind')!r}"))
            continue
        adapters.append(builder(entry, fetcher))

    return RegistryResult(adapters=adapters, skipped=skipped)
