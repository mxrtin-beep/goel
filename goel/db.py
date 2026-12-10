"""
SQLite persistence for PersonRecord data plus candidate-match tracking.

Two things live here:

1. Records, upserted by (source, source_case_id) on every ingestion run.
   We track first_seen_at / last_seen_at / last_changed_at and an `active`
   flag per source, so:
     - re-ingesting unchanged data is a cheap no-op (content-hash compare
       skips the write, only bumps last_seen_at)
     - a case that disappears from a source's feed (resolved, closed,
       pulled) gets marked inactive rather than silently staying in the
       "active" pool forever, or being deleted outright and losing history
2. Candidate matches (goel.match.scoring.MatchResult), persisted keyed by
   the (missing, unidentified) record pair, so a daily run can report only
   *new* candidates, and a human reviewer's dismiss/confirm decision
   sticks instead of resurfacing the same pair every day.

Deliberately plain sqlite3 + hand-written SQL, no ORM: the schema is
small, stable, and reading the SQL directly is easier than reading it
through a mapper for a project this size.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from goel.match.model import PopulationModel
from goel.match.scoring import MatchExplanation, MatchResult, score_pair
from goel.schema import PersonRecord, RecordType, record_from_dict, record_to_dict

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    source TEXT NOT NULL,
    source_case_id TEXT NOT NULL,
    record_type TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_changed_at TEXT NOT NULL,
    deactivated_at TEXT,
    PRIMARY KEY (source, source_case_id)
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL,
    records_seen INTEGER,
    records_new INTEGER,
    records_updated INTEGER,
    records_unchanged INTEGER,
    records_deactivated INTEGER,
    error TEXT
);

CREATE TABLE IF NOT EXISTS candidate_matches (
    missing_key TEXT NOT NULL,
    unidentified_key TEXT NOT NULL,
    score REAL NOT NULL,
    explanations_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (missing_key, unidentified_key)
);
"""

CANDIDATE_STATUSES = ("new", "confirmed", "dismissed")


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class UpsertStats:
    source: str
    seen: int = 0
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    deactivated: int = 0


def _content_hash(record: PersonRecord) -> str:
    payload = json.dumps(record_to_dict(record), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def upsert_records(
    conn: sqlite3.Connection,
    records: list[PersonRecord],
    source: str,
    run_at: str | None = None,
) -> UpsertStats:
    """Upsert one source's records for one ingestion run. Any record
    previously active for this `source` that isn't in `records` this call
    is deactivated (not deleted) — including the case where `records` is
    empty, which means "this source's feed now has zero cases", not "skip
    this run". A source whose fetch failed should raise before calling
    this, not call it with []."""
    run_at = run_at or utcnow_iso()
    stats = UpsertStats(source=source)
    seen_ids: set[str] = set()

    for record in records:
        if record.source != source:
            raise ValueError(f"record.source={record.source!r} != source={source!r}")
        stats.seen += 1
        seen_ids.add(record.source_case_id)
        content_hash = _content_hash(record)
        data_json = json.dumps(record_to_dict(record))

        existing = conn.execute(
            "SELECT content_hash FROM records WHERE source=? AND source_case_id=?",
            (source, record.source_case_id),
        ).fetchone()

        if existing is None:
            conn.execute(
                """INSERT INTO records
                   (source, source_case_id, record_type, content_hash, data_json,
                    active, first_seen_at, last_seen_at, last_changed_at, deactivated_at)
                   VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, NULL)""",
                (
                    source, record.source_case_id, RecordType(record.record_type).value,
                    content_hash, data_json, run_at, run_at, run_at,
                ),
            )
            stats.new += 1
        elif existing["content_hash"] != content_hash:
            conn.execute(
                """UPDATE records SET record_type=?, content_hash=?, data_json=?,
                       active=1, last_seen_at=?, last_changed_at=?, deactivated_at=NULL
                   WHERE source=? AND source_case_id=?""",
                (
                    RecordType(record.record_type).value, content_hash, data_json,
                    run_at, run_at, source, record.source_case_id,
                ),
            )
            stats.updated += 1
        else:
            conn.execute(
                """UPDATE records SET active=1, last_seen_at=?, deactivated_at=NULL
                   WHERE source=? AND source_case_id=?""",
                (run_at, source, record.source_case_id),
            )
            stats.unchanged += 1

    if seen_ids:
        placeholders = ",".join("?" for _ in seen_ids)
        cur = conn.execute(
            f"""UPDATE records SET active=0, deactivated_at=?
                WHERE source=? AND active=1 AND source_case_id NOT IN ({placeholders})""",
            (run_at, source, *seen_ids),
        )
    else:
        cur = conn.execute(
            "UPDATE records SET active=0, deactivated_at=? WHERE source=? AND active=1",
            (run_at, source),
        )
    stats.deactivated = cur.rowcount

    conn.commit()
    return stats


def load_active_records(
    conn: sqlite3.Connection, record_types: list[RecordType] | None = None
) -> list[PersonRecord]:
    query = "SELECT data_json FROM records WHERE active=1"
    params: list = []
    if record_types:
        placeholders = ",".join("?" for _ in record_types)
        query += f" AND record_type IN ({placeholders})"
        params.extend(RecordType(rt).value for rt in record_types)
    rows = conn.execute(query, params).fetchall()
    return [record_from_dict(json.loads(row["data_json"])) for row in rows]


def record_ingestion_run(
    conn: sqlite3.Connection,
    source: str,
    started_at: str,
    finished_at: str,
    stats: UpsertStats | None,
    error: str | None,
) -> None:
    conn.execute(
        """INSERT INTO ingestion_runs
           (source, started_at, finished_at, status, records_seen, records_new,
            records_updated, records_unchanged, records_deactivated, error)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            source, started_at, finished_at, "error" if error else "ok",
            stats.seen if stats else None,
            stats.new if stats else None,
            stats.updated if stats else None,
            stats.unchanged if stats else None,
            stats.deactivated if stats else None,
            error,
        ),
    )
    conn.commit()


def _explanations_json(result: MatchResult) -> str:
    return json.dumps(
        [{"field": e.field, "score": e.score, "reason": e.reason, "bits": e.bits} for e in result.explanations]
    )


def upsert_candidates(
    conn: sqlite3.Connection, results: list[MatchResult], run_at: str | None = None
) -> list[MatchResult]:
    """Persist match results keyed by (missing.key, unidentified.key).
    Returns the subset newly inserted this call — what a daily job should
    surface as "new today". A pair already in the table (even if
    'dismissed' by a reviewer) just gets its score/last_seen_at refreshed,
    and is not re-reported as new."""
    run_at = run_at or utcnow_iso()
    new_results = []
    for result in results:
        mkey, ukey = result.missing.key, result.unidentified.key
        explanations_json = _explanations_json(result)
        existing = conn.execute(
            "SELECT 1 FROM candidate_matches WHERE missing_key=? AND unidentified_key=?",
            (mkey, ukey),
        ).fetchone()
        if existing is None:
            conn.execute(
                """INSERT INTO candidate_matches
                   (missing_key, unidentified_key, score, explanations_json, status,
                    first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, ?, 'new', ?, ?)""",
                (mkey, ukey, result.total_score, explanations_json, run_at, run_at),
            )
            new_results.append(result)
        else:
            conn.execute(
                """UPDATE candidate_matches SET score=?, explanations_json=?, last_seen_at=?
                   WHERE missing_key=? AND unidentified_key=?""",
                (result.total_score, explanations_json, run_at, mkey, ukey),
            )
    conn.commit()
    return new_results


def refresh_candidate_scores(conn: sqlite3.Connection, model: PopulationModel | None = None) -> int:
    """Re-score every already-persisted candidate pair against the
    current scoring logic, not just whatever find_candidates()
    rediscovers this run.

    upsert_candidates only ever updates a pair's stored score when that
    pair is in the list find_candidates() hands it — which only contains
    pairs that still clear min_score *and* fit inside top_n this run. A
    pair that was a false positive under old scoring logic, and would
    score 0 under new logic, is never handed back to upsert_candidates
    once it stops qualifying — its stale (and now wrong) old score just
    sits in the table forever, since nothing ever looks at it again.
    Found 2026-12-09: a scoring fix that was supposed to eliminate two
    reviewer-flagged false positives didn't change their stored
    candidates at all, for exactly this reason. Call this before (or
    instead of relying solely on) the find_candidates() sweep whenever
    scoring logic changes, so existing candidates reflect it too —
    get_active_candidates' `WHERE score >= ?` then naturally stops
    surfacing ones that no longer qualify, with no delete needed.

    Returns how many stored pairs had a score that changed."""
    model = model or PopulationModel(load_active_records(conn))
    rows = conn.execute("SELECT missing_key, unidentified_key, score FROM candidate_matches").fetchall()
    changed = 0
    for row in rows:
        missing = _record_by_key(conn, row["missing_key"])
        unidentified = _record_by_key(conn, row["unidentified_key"])
        if missing is None or unidentified is None:
            continue  # record removed from the DB entirely; leave the stored row as-is
        result = score_pair(missing, unidentified, model)
        if result.total_score != row["score"]:
            changed += 1
        explanations_json = _explanations_json(result)
        conn.execute(
            "UPDATE candidate_matches SET score=?, explanations_json=? WHERE missing_key=? AND unidentified_key=?",
            (result.total_score, explanations_json, row["missing_key"], row["unidentified_key"]),
        )
    conn.commit()
    return changed


def set_candidate_status(
    conn: sqlite3.Connection, missing_key: str, unidentified_key: str, status: str
) -> bool:
    if status not in CANDIDATE_STATUSES:
        raise ValueError(f"status must be one of {CANDIDATE_STATUSES}, got {status!r}")
    cur = conn.execute(
        "UPDATE candidate_matches SET status=? WHERE missing_key=? AND unidentified_key=?",
        (status, missing_key, unidentified_key),
    )
    conn.commit()
    return cur.rowcount > 0


def _record_by_key(conn: sqlite3.Connection, key: str) -> PersonRecord | None:
    """Only returns a currently-active record — a deactivated one (its
    source retired, or the specific case removed from a still-active
    source) is treated exactly like one deleted outright: both
    get_active_candidates and refresh_candidate_scores already skip a
    pair when either side comes back None here. Before this filter, a
    source retired months ago (e.g. Cook County / Oregon, disabled
    2026-12-01) left its old near-1.0 candidate pairs sitting in
    candidate_matches forever, since their records still technically
    existed (deactivated, not deleted) — found 2026-12-10 when a human
    reviewer saw dozens of them still in the report, half the candidates
    that run."""
    source, source_case_id = key.split(":", 1)
    row = conn.execute(
        "SELECT data_json FROM records WHERE source=? AND source_case_id=? AND active=1",
        (source, source_case_id),
    ).fetchone()
    return record_from_dict(json.loads(row["data_json"])) if row else None


def get_active_candidates(
    conn: sqlite3.Connection,
    min_score: float = 0.0,
    exclude_statuses: tuple[str, ...] = ("dismissed",),
) -> list[MatchResult]:
    """Reconstructs MatchResults from persisted candidates, hydrated with
    current record data, for rendering. Excludes 'dismissed' pairs by
    default so a reviewer's decision actually stops the report from
    resurfacing them."""
    placeholders = ",".join("?" for _ in exclude_statuses) or "''"
    rows = conn.execute(
        f"""SELECT missing_key, unidentified_key, score, explanations_json
            FROM candidate_matches
            WHERE score >= ? AND status NOT IN ({placeholders})
            ORDER BY score DESC""",
        (min_score, *exclude_statuses),
    ).fetchall()

    results = []
    for row in rows:
        missing = _record_by_key(conn, row["missing_key"])
        unidentified = _record_by_key(conn, row["unidentified_key"])
        if missing is None or unidentified is None:
            continue  # record was removed from the DB entirely, not just deactivated
        explanations = [MatchExplanation(**e) for e in json.loads(row["explanations_json"])]
        results.append(
            MatchResult(missing, unidentified, row["score"], explanations, sum(e.bits for e in explanations))
        )
    return results


def summarize(conn: sqlite3.Connection) -> dict:
    """A quick human-readable snapshot of DB state, for the CLI's `status`
    command — counts by type/source, candidate counts by status, and
    recent ingestion runs, without anyone needing to write SQL by hand."""
    by_type = conn.execute(
        "SELECT record_type, COUNT(*) c FROM records WHERE active=1 GROUP BY record_type"
    ).fetchall()
    by_source = conn.execute(
        "SELECT source, COUNT(*) c FROM records WHERE active=1 GROUP BY source"
    ).fetchall()
    candidates = conn.execute(
        "SELECT status, COUNT(*) c FROM candidate_matches GROUP BY status"
    ).fetchall()
    recent_runs = conn.execute(
        """SELECT source, started_at, finished_at, status, records_new, records_updated,
                  records_deactivated, error
           FROM ingestion_runs ORDER BY id DESC LIMIT 20"""
    ).fetchall()
    return {
        "active_records_by_type": {r["record_type"]: r["c"] for r in by_type},
        "active_records_by_source": {r["source"]: r["c"] for r in by_source},
        "candidates_by_status": {r["status"]: r["c"] for r in candidates},
        "recent_ingestion_runs": [dict(r) for r in recent_runs],
    }
