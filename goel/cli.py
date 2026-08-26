"""
Command-line entry point for the real (persistent, scheduled) pipeline.

    python -m goel.cli init-db
    python -m goel.cli ingest                 # pull every enabled source, upsert into the DB
    python -m goel.cli match                  # re-score all active records, persist candidates
    python -m goel.cli daily                  # ingest + match + write reports; the one command
                                               # a cron / GitHub Actions schedule should call
    python -m goel.cli status                 # quick counts: records, sources, candidates
    python -m goel.cli review <missing_key> <unidentified_key> --status dismissed|confirmed|new
    python -m goel.cli add-record --case-id ... --type missing   # hand-enter one case; see below

`main.py` at the repo root is still the simplest possible demo (sample
data only, no DB, no persistence) — this is the real thing it scaffolds
towards. Both are fine entry points depending on what you're doing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from goel import db
from goel.ingest.base import person_record_from_mapping
from goel.ingest.fetch import FetchError, HostNotAllowed, PoliteFetcher, RobotsDisallowed
from goel.ingest.registry import build_adapters, load_config
from goel.match.pipeline import find_candidates
from goel.report import render_markdown
from goel.schema import RecordType, Sex

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "data" / "goel.db"
DEFAULT_REPORTS_DIR = REPO_ROOT / "reports"

# Ingestion failures a single misbehaving source can raise without taking
# down the whole run. Anything else propagates — better a loud crash than
# a silently-wrong database.
_EXPECTED_ADAPTER_ERRORS = (FetchError, HostNotAllowed, RobotsDisallowed, ValueError, KeyError, OSError)


def _step_summary(text: str) -> None:
    print(text)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a") as f:
            f.write(text + "\n")


def cmd_init_db(args: argparse.Namespace) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    print(f"Initialized database at {args.db}")


def run_ingestion(conn, config: dict, base_dir: Path) -> None:
    registry_result = build_adapters(config, base_dir=base_dir, fetcher=PoliteFetcher())
    for name, reason in registry_result.skipped:
        print(f"[skip] {name}: {reason}")

    for adapter in registry_result.adapters:
        started_at = db.utcnow_iso()
        try:
            records = adapter.load()
            finished_at = db.utcnow_iso()
            stats = db.upsert_records(conn, records, source=adapter.source_name, run_at=finished_at)
            db.record_ingestion_run(conn, adapter.source_name, started_at, finished_at, stats, error=None)
            print(
                f"[ok] {adapter.source_name}: seen={stats.seen} new={stats.new} "
                f"updated={stats.updated} unchanged={stats.unchanged} deactivated={stats.deactivated}"
            )
        except _EXPECTED_ADAPTER_ERRORS as e:
            finished_at = db.utcnow_iso()
            db.record_ingestion_run(conn, adapter.source_name, started_at, finished_at, None, error=str(e))
            print(f"[error] {adapter.source_name}: {e}", file=sys.stderr)


def cmd_ingest(args: argparse.Namespace) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    config = load_config(args.config)
    run_ingestion(conn, config, base_dir=Path(args.base_dir))


def run_matching(conn, config: dict) -> tuple[list, list]:
    """Returns (all_active_candidates, new_this_run)."""
    records = db.load_active_records(conn)
    results = find_candidates(
        records,
        min_score=config.get("min_score", 0.5),
        top_n=config.get("top_n", 50),
    )
    new_results = db.upsert_candidates(conn, results)
    all_active = db.get_active_candidates(conn, min_score=config.get("min_score", 0.5))
    return all_active, new_results


def cmd_match(args: argparse.Namespace) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    config = load_config(args.config)
    all_active, new_results = run_matching(conn, config)
    print(f"{len(all_active)} active candidate(s), {len(new_results)} new this run")


def _write_reports(all_active: list, new_results: list, reports_dir: Path) -> None:
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / "candidates.md"
    new_candidates_path = reports_dir / "new_candidates.md"

    report_path.write_text(render_markdown(all_active))
    if new_results:
        new_candidates_path.write_text(render_markdown(new_results))
    elif new_candidates_path.exists():
        new_candidates_path.write_text(render_markdown([]))


def cmd_daily(args: argparse.Namespace) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    config = load_config(args.config)

    run_ingestion(conn, config, base_dir=Path(args.base_dir))
    all_active, new_results = run_matching(conn, config)
    _write_reports(all_active, new_results, Path(args.reports_dir))

    summary = db.summarize(conn)
    _step_summary("## Goel daily check")
    _step_summary(f"- Active records by type: {summary['active_records_by_type']}")
    _step_summary(f"- Active records by source: {summary['active_records_by_source']}")
    _step_summary(f"- Candidates by status: {summary['candidates_by_status']}")
    _step_summary(f"- **{len(new_results)} new candidate pair(s) since last run**")
    _step_summary(f"- {len(all_active)} total active candidate pair(s)")


def cmd_status(args: argparse.Namespace) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    summary = db.summarize(conn)
    print("Active records by type:", summary["active_records_by_type"])
    print("Active records by source:", summary["active_records_by_source"])
    print("Candidates by status:", summary["candidates_by_status"])
    print("\nRecent ingestion runs:")
    for run in summary["recent_ingestion_runs"]:
        print(f"  {run}")


def _split_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.replace("|", ",").split(",") if v.strip()]


def _prompt_field(label: str, current, no_prompt: bool, caster=lambda x: x):
    """Return `current` if already given via a flag; otherwise prompt for
    it (unless --no-prompt), casting the input and returning None on a
    blank answer or a bad cast (a bad cast is reported and treated as
    unset — the record-level validation in cmd_add_record catches
    anything that actually matters, e.g. an invalid `type`/`sex`)."""
    if current is not None:
        return current
    if no_prompt:
        return None
    raw = input(f"{label}: ").strip()
    if not raw:
        return None
    try:
        return caster(raw)
    except ValueError:
        print(f"  (couldn't parse {raw!r}, leaving blank)")
        return None


def cmd_add_record(args: argparse.Namespace) -> None:
    """The 'worst case: someone manually searches and types it in' path —
    every other adapter (open feed, CSV/JSON manual export) exists to
    avoid needing this, but for a source that's gated, or a single case
    found via a news article or a tip, this is the fallback: fill in what
    you know (a prompt for anything not passed as a flag, unless
    --no-prompt), and the record lands in a manual-export file, which
    `goel ingest` / `goel daily` already knows how to pick up — matching,
    dedup, and the daily report all just work on it from there, same as
    any other source."""
    no_prompt = args.no_prompt
    item = {
        "case_id": args.case_id,
        "type": args.type,
        "name": _prompt_field("Name (blank if unknown)", args.name, no_prompt),
        "sex": _prompt_field("Sex (male/female/unknown, blank=unknown)", args.sex, no_prompt),
        "age_min": _prompt_field("Age min", args.age_min, no_prompt, int),
        "age_max": _prompt_field("Age max", args.age_max, no_prompt, int),
        "height_in_min": _prompt_field("Height min (inches)", args.height_min, no_prompt, int),
        "height_in_max": _prompt_field("Height max (inches)", args.height_max, no_prompt, int),
        "weight_lb_min": _prompt_field("Weight min (lb)", args.weight_min, no_prompt, int),
        "weight_lb_max": _prompt_field("Weight max (lb)", args.weight_max, no_prompt, int),
        "race_ethnicity": _prompt_field("Race/ethnicity", args.race, no_prompt),
        "hair_color": _prompt_field("Hair color", args.hair, no_prompt),
        "eye_color": _prompt_field("Eye color", args.eye, no_prompt),
        "distinctive_features": _split_list(
            _prompt_field("Distinctive features (comma-separated)", args.features, no_prompt)
        ),
        "event_date": _prompt_field("Event date, missing/found (YYYY-MM-DD)", args.event_date, no_prompt),
        "event_date_is_estimate": bool(args.event_estimate),
        "location_text": _prompt_field("Location description", args.location, no_prompt),
        "state": _prompt_field("State (2-letter)", args.state, no_prompt),
        "county": _prompt_field("County", args.county, no_prompt),
        "narrative": _prompt_field("Narrative / notes", args.narrative, no_prompt),
        "photo_urls": _split_list(_prompt_field("Photo URLs (comma-separated)", args.photos, no_prompt)),
        "source_url": _prompt_field("Source URL (where you found this — a news article, a site, ...)", args.source_url, no_prompt),
    }
    item = {k: v for k, v in item.items() if v not in (None, [], "")}
    item["case_id"] = args.case_id
    item["type"] = args.type

    try:
        person_record_from_mapping(item, source_name="_validate")
    except (ValueError, KeyError) as e:
        print(f"Invalid record, not saved: {e}", file=sys.stderr)
        sys.exit(1)

    path = Path(args.file)
    path.parent.mkdir(parents=True, exist_ok=True)
    records = json.loads(path.read_text()) if path.exists() else []
    records = [r for r in records if r.get("case_id") != item["case_id"]]
    records.append(item)
    path.write_text(json.dumps(records, indent=2, sort_keys=True) + "\n")

    print(f"Saved {item['case_id']} ({item['type']}) to {path}")
    print(f"It'll be ingested as source {path.stem!r} on the next `goel ingest` / `goel daily` run.")


def cmd_review(args: argparse.Namespace) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    ok = db.set_candidate_status(conn, args.missing_key, args.unidentified_key, args.status)
    if not ok:
        print(f"No candidate found for {args.missing_key} / {args.unidentified_key}", file=sys.stderr)
        sys.exit(1)
    print(f"Set {args.missing_key} / {args.unidentified_key} -> {args.status}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="goel", description=__doc__)
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Path to the SQLite database file")
    parser.add_argument("--config", default=None, help="Path to sources config JSON (default: config/sources.json)")
    parser.add_argument("--base-dir", default=str(REPO_ROOT), help="Base dir for resolving manual_exports_dir")
    parser.add_argument(
        "--reports-dir", default=str(DEFAULT_REPORTS_DIR), help="Directory to write candidates.md / new_candidates.md into"
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Create the database and tables if they don't exist").set_defaults(func=cmd_init_db)
    sub.add_parser("ingest", help="Run all enabled adapters and upsert into the database").set_defaults(func=cmd_ingest)
    sub.add_parser("match", help="Re-score all active records and persist candidates").set_defaults(func=cmd_match)
    sub.add_parser("daily", help="ingest + match + write reports — the scheduled entry point").set_defaults(func=cmd_daily)
    sub.add_parser("status", help="Print database counts").set_defaults(func=cmd_status)

    add_record = sub.add_parser(
        "add-record",
        help="Hand-enter one case (prompts for anything not given as a flag) into a manual-export file",
    )
    add_record.add_argument("--case-id", required=True, help="Your own identifier for this case, unique within --file")
    add_record.add_argument("--type", required=True, choices=[t.value for t in RecordType])
    add_record.add_argument(
        "--file",
        default=str(REPO_ROOT / "data" / "manual_exports" / "human_entered.json"),
        help="Manual-export file to add/update this record in — source name is its filename stem",
    )
    add_record.add_argument("--no-prompt", action="store_true", help="Don't prompt for unset fields — leave them blank")
    add_record.add_argument("--name")
    add_record.add_argument("--sex", choices=[s.value for s in Sex])
    add_record.add_argument("--age-min", type=int)
    add_record.add_argument("--age-max", type=int)
    add_record.add_argument("--height-min", type=int, help="inches")
    add_record.add_argument("--height-max", type=int, help="inches")
    add_record.add_argument("--weight-min", type=int, help="pounds")
    add_record.add_argument("--weight-max", type=int, help="pounds")
    add_record.add_argument("--race")
    add_record.add_argument("--hair")
    add_record.add_argument("--eye")
    add_record.add_argument("--features", help="comma-separated distinctive features")
    add_record.add_argument("--event-date", help="YYYY-MM-DD — when missing, or when found")
    add_record.add_argument("--event-estimate", action="store_true", help="the event date above is an estimate")
    add_record.add_argument("--location")
    add_record.add_argument("--state", help="2-letter state code")
    add_record.add_argument("--county")
    add_record.add_argument("--narrative")
    add_record.add_argument("--photos", help="comma-separated photo URLs")
    add_record.add_argument("--source-url", help="where you found this — a news article, a site, a tip")
    add_record.set_defaults(func=cmd_add_record)

    review = sub.add_parser("review", help="Set a candidate pair's review status")
    review.add_argument("missing_key", help="e.g. namus:MP-0001")
    review.add_argument("unidentified_key", help="e.g. namus:UP-9001")
    review.add_argument("--status", choices=db.CANDIDATE_STATUSES, required=True)
    review.set_defaults(func=cmd_review)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.config is None:
        args.config = str(REPO_ROOT / "config" / "sources.json")
    args.func(args)


if __name__ == "__main__":
    main()
