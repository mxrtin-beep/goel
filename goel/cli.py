"""
Command-line entry point for the real (persistent, scheduled) pipeline.

    python -m goel.cli init-db
    python -m goel.cli ingest                 # pull every enabled source, upsert into the DB
    python -m goel.cli match                  # re-score all active records, persist candidates
    python -m goel.cli daily                  # ingest + match + write reports; the one command
                                               # a cron / GitHub Actions schedule should call
    python -m goel.cli status                 # quick counts: records, sources, candidates
    python -m goel.cli review <missing_key> <unidentified_key> --status dismissed|confirmed|new

`main.py` at the repo root is still the simplest possible demo (sample
data only, no DB, no persistence) — this is the real thing it scaffolds
towards. Both are fine entry points depending on what you're doing.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from goel import db
from goel.ingest.fetch import FetchError, HostNotAllowed, PoliteFetcher, RobotsDisallowed
from goel.ingest.registry import build_adapters, load_config
from goel.match.pipeline import find_candidates
from goel.report import render_markdown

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
    # Re-score every already-persisted candidate first — see
    # db.refresh_candidate_scores's docstring for why this has to happen
    # unconditionally, not just for pairs find_candidates() rediscovers
    # below: otherwise a scoring-logic fix never reaches candidates that
    # no longer qualify under it, and they keep surfacing with their old,
    # wrong score forever.
    db.refresh_candidate_scores(conn)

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
