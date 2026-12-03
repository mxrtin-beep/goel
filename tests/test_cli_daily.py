"""
End-to-end test of the real pipeline: manual-export file on disk -> `goel
daily` -> SQLite DB + Markdown reports, run twice to check "new today"
behavior, plus the review workflow silencing a dismissed candidate.
Entirely offline — no config/sources.json entries are enabled, so no
network code path is exercised here (see test_fetch.py / test_open_feed.py
for that).
"""

import json

import pytest

from goel import db
from goel.cli import main

SAMPLE = [
    {
        "case_id": "MP-0001", "type": "missing", "name": "Sam Traveler", "sex": "male",
        "age_min": 24, "age_max": 30, "height_in_min": 69, "height_in_max": 71,
        "race_ethnicity": "White", "distinctive_features": ["tattoo eagle left forearm"],
        "event_date": "1995-05-30", "state": "AZ",
        "narrative": "left home", "source_url": "https://example.org/mp-0001",
    },
    {
        "case_id": "UP-9001", "type": "unidentified", "sex": "male",
        "age_min": 25, "age_max": 35, "height_in_min": 68, "height_in_max": 71,
        "race_ethnicity": "White", "distinctive_features": ["tattoo of an eagle on left forearm"],
        "event_date": "1995-06-12", "state": "TX",
        "narrative": "found deceased", "source_url": "https://example.org/up-9001",
    },
]


@pytest.fixture
def project(tmp_path):
    manual_dir = tmp_path / "data" / "manual_exports"
    manual_dir.mkdir(parents=True)
    (manual_dir / "testsource.json").write_text(json.dumps(SAMPLE))

    config_path = tmp_path / "sources.json"
    config_path.write_text(
        json.dumps({"manual_exports_dir": "data/manual_exports", "sources": [], "min_score": 0.5})
    )

    return {
        "db": tmp_path / "goel.db",
        "config": config_path,
        "base_dir": tmp_path,
        "reports_dir": tmp_path / "reports",
    }


def _run_daily(project):
    main(
        [
            "--db", str(project["db"]),
            "--config", str(project["config"]),
            "--base-dir", str(project["base_dir"]),
            "--reports-dir", str(project["reports_dir"]),
            "daily",
        ]
    )


def test_daily_command_ingests_matches_and_writes_reports(project):
    _run_daily(project)

    assert project["db"].exists()
    candidates_md = (project["reports_dir"] / "candidates.md").read_text()
    assert "MP-0001" in candidates_md
    assert "UP-9001" in candidates_md

    new_md = (project["reports_dir"] / "new_candidates.md").read_text()
    assert "MP-0001" in new_md

    conn = db.connect(str(project["db"]))
    summary = db.summarize(conn)
    assert summary["active_records_by_type"] == {"missing": 1, "unidentified": 1}
    assert summary["candidates_by_status"] == {"new": 1}


def test_second_daily_run_reports_nothing_new_but_keeps_full_report(project):
    _run_daily(project)
    _run_daily(project)

    new_md = (project["reports_dir"] / "new_candidates.md").read_text()
    assert "0 candidate pair(s)" in new_md

    candidates_md = (project["reports_dir"] / "candidates.md").read_text()
    assert "MP-0001" in candidates_md  # still active, still reported


def test_review_dismiss_removes_candidate_from_next_report(project):
    _run_daily(project)

    main(["--db", str(project["db"]), "review", "testsource:MP-0001", "testsource:UP-9001", "--status", "dismissed"])

    _run_daily(project)

    candidates_md = (project["reports_dir"] / "candidates.md").read_text()
    assert "MP-0001" not in candidates_md


def test_review_unknown_pair_exits_nonzero(project):
    _run_daily(project)
    with pytest.raises(SystemExit):
        main(["--db", str(project["db"]), "review", "testsource:nope", "testsource:nope2", "--status", "dismissed"])
