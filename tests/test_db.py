from datetime import date

import pytest

from goel import db
from goel.match.scoring import score_pair
from goel.schema import CaseEvent, PersonRecord, PhysicalDescription, RecordType, Sex


def make_record(source, case_id, record_type, **physical_kwargs) -> PersonRecord:
    return PersonRecord(
        source=source,
        source_case_id=case_id,
        record_type=record_type,
        physical=PhysicalDescription(**physical_kwargs),
        event=CaseEvent(event_date=date(2000, 1, 1), state="TX"),
        name="Jane Doe" if record_type != RecordType.UNIDENTIFIED else None,
    )


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    return c


def test_upsert_new_records_are_counted_new(conn):
    records = [make_record("src", "1", RecordType.MISSING, sex=Sex.MALE)]
    stats = db.upsert_records(conn, records, source="src")
    assert stats.seen == 1
    assert stats.new == 1
    assert stats.updated == 0
    assert stats.unchanged == 0


def test_reingesting_identical_data_is_unchanged_not_updated(conn):
    records = [make_record("src", "1", RecordType.MISSING, sex=Sex.MALE)]
    db.upsert_records(conn, records, source="src")
    stats = db.upsert_records(conn, records, source="src")
    assert stats.new == 0
    assert stats.unchanged == 1
    assert stats.updated == 0


def test_changed_record_is_counted_updated(conn):
    db.upsert_records(conn, [make_record("src", "1", RecordType.MISSING, sex=Sex.MALE)], source="src")
    stats = db.upsert_records(
        conn, [make_record("src", "1", RecordType.MISSING, sex=Sex.MALE, age_min=30)], source="src"
    )
    assert stats.updated == 1
    assert stats.new == 0


def test_record_missing_from_a_later_run_is_deactivated_not_deleted(conn):
    db.upsert_records(
        conn,
        [
            make_record("src", "1", RecordType.MISSING, sex=Sex.MALE),
            make_record("src", "2", RecordType.MISSING, sex=Sex.FEMALE),
        ],
        source="src",
    )
    stats = db.upsert_records(conn, [make_record("src", "1", RecordType.MISSING, sex=Sex.MALE)], source="src")
    assert stats.deactivated == 1

    active = db.load_active_records(conn)
    assert {r.source_case_id for r in active} == {"1"}

    # still in the DB, just inactive
    row = conn.execute("SELECT active FROM records WHERE source_case_id='2'").fetchone()
    assert row["active"] == 0


def test_empty_ingest_deactivates_everything_for_that_source(conn):
    db.upsert_records(conn, [make_record("src", "1", RecordType.MISSING, sex=Sex.MALE)], source="src")
    stats = db.upsert_records(conn, [], source="src")
    assert stats.deactivated == 1
    assert db.load_active_records(conn) == []


def test_upsert_rejects_record_source_mismatch(conn):
    with pytest.raises(ValueError):
        db.upsert_records(conn, [make_record("other", "1", RecordType.MISSING)], source="src")


def test_load_active_records_filters_by_type(conn):
    db.upsert_records(
        conn,
        [
            make_record("src", "1", RecordType.MISSING, sex=Sex.MALE),
            make_record("src", "2", RecordType.UNIDENTIFIED, sex=Sex.MALE),
            make_record("src", "3", RecordType.UNCLAIMED, sex=Sex.MALE),
        ],
        source="src",
    )
    missing_only = db.load_active_records(conn, record_types=[RecordType.MISSING])
    assert {r.source_case_id for r in missing_only} == {"1"}


def test_record_roundtrips_through_db_including_name_and_narrative(conn):
    original = PersonRecord(
        source="src",
        source_case_id="1",
        record_type=RecordType.MISSING,
        physical=PhysicalDescription(sex=Sex.FEMALE, age_min=20, distinctive_features=["scar"]),
        event=CaseEvent(event_date=date(1999, 3, 4), state="OH", location_text="somewhere"),
        name="Jane Doe",
        narrative="walked away from home",
        source_url="https://example.org/1",
    )
    db.upsert_records(conn, [original], source="src")
    [loaded] = db.load_active_records(conn)
    assert loaded.name == "Jane Doe"
    assert loaded.narrative == "walked away from home"
    assert loaded.physical.distinctive_features == ["scar"]
    assert loaded.event.event_date == date(1999, 3, 4)
    assert loaded.source_url == "https://example.org/1"


def test_ingestion_run_is_recorded(conn):
    stats = db.upsert_records(conn, [make_record("src", "1", RecordType.MISSING)], source="src")
    db.record_ingestion_run(conn, "src", db.utcnow_iso(), db.utcnow_iso(), stats, error=None)
    runs = db.summarize(conn)["recent_ingestion_runs"]
    assert len(runs) == 1
    assert runs[0]["source"] == "src"
    assert runs[0]["status"] == "ok"


def test_ingestion_run_records_errors(conn):
    db.record_ingestion_run(conn, "src", db.utcnow_iso(), db.utcnow_iso(), None, error="boom")
    runs = db.summarize(conn)["recent_ingestion_runs"]
    assert runs[0]["status"] == "error"
    assert runs[0]["error"] == "boom"


# -- candidate matches --------------------------------------------------


def _matching_pair():
    m = make_record("src", "MP-1", RecordType.MISSING, sex=Sex.MALE, age_min=25, age_max=30, race_ethnicity="White")
    u = make_record(
        "src", "UP-1", RecordType.UNIDENTIFIED, sex=Sex.MALE, age_min=26, age_max=31, race_ethnicity="White"
    )
    return score_pair(m, u)


def test_new_candidate_is_returned_as_new(conn):
    result = _matching_pair()
    new = db.upsert_candidates(conn, [result])
    assert len(new) == 1
    assert new[0].missing.source_case_id == "MP-1"


def test_reseeing_same_candidate_is_not_new_again(conn):
    result = _matching_pair()
    db.upsert_candidates(conn, [result])
    new_again = db.upsert_candidates(conn, [result])
    assert new_again == []


def test_refresh_candidate_scores_corrects_a_stale_score(conn):
    # Regression test: upsert_candidates only ever updates a pair's score
    # when find_candidates() hands it that pair again — a pair that no
    # longer qualifies under newer scoring logic is never revisited, so
    # its old, wrong score just sits in the table forever. Simulates that
    # by inserting a pair at a stale (fake, too-high) score and real
    # records that score_pair would currently put much lower, then
    # checking refresh_candidate_scores actually corrects it.
    m = make_record("src", "MP-1", RecordType.MISSING, sex=Sex.MALE, race_ethnicity="White")
    u = make_record("src", "UP-1", RecordType.UNIDENTIFIED, sex=Sex.FEMALE, race_ethnicity="White")
    # Both in one call: upsert_records deactivates any previously-active
    # record for this source that isn't in the current call's list, so
    # two separate single-record calls to the same source would
    # deactivate each other's record.
    db.upsert_records(conn, [m, u], source="src")
    stale_result = score_pair(
        make_record("src", "MP-1", RecordType.MISSING, sex=Sex.MALE, age_min=25, age_max=30, race_ethnicity="White"),
        make_record("src", "UP-1", RecordType.UNIDENTIFIED, sex=Sex.MALE, age_min=26, age_max=31, race_ethnicity="White"),
    )
    db.upsert_candidates(conn, [stale_result])
    assert stale_result.total_score > 0.0  # sanity check the fake stored score is actually stale

    changed = db.refresh_candidate_scores(conn)
    assert changed == 1
    row = conn.execute(
        "SELECT score FROM candidate_matches WHERE missing_key=? AND unidentified_key=?", (m.key, u.key)
    ).fetchone()
    # m and u (the real stored records) are a known sex mismatch, so the
    # real score_pair result is 0.0 — refresh must overwrite the stale
    # stored score with this, not leave the old one in place.
    assert row["score"] == 0.0


def test_dismissed_candidate_excluded_from_active_list(conn):
    result = _matching_pair()
    # get_active_candidates hydrates from the records table, so (as in real
    # usage via run_matching) the underlying records must be upserted too.
    db.upsert_records(conn, [result.missing, result.unidentified], source="src")
    db.upsert_candidates(conn, [result])
    mkey, ukey = result.missing.key, result.unidentified.key

    active = db.get_active_candidates(conn, min_score=0.0)
    assert len(active) == 1

    ok = db.set_candidate_status(conn, mkey, ukey, "dismissed")
    assert ok is True

    active = db.get_active_candidates(conn, min_score=0.0)
    assert active == []


def test_set_status_on_unknown_pair_returns_false(conn):
    assert db.set_candidate_status(conn, "src:nope", "src:nope2", "dismissed") is False


def test_set_status_rejects_unknown_status(conn):
    with pytest.raises(ValueError):
        db.set_candidate_status(conn, "src:1", "src:2", "not-a-real-status")


def test_get_active_candidates_hydrates_full_records(conn):
    m = make_record("src", "MP-1", RecordType.MISSING, sex=Sex.MALE)
    u = make_record("src", "UP-1", RecordType.UNIDENTIFIED, sex=Sex.MALE)
    db.upsert_records(conn, [m, u], source="src")
    result = score_pair(m, u)
    db.upsert_candidates(conn, [result])

    [hydrated] = db.get_active_candidates(conn, min_score=0.0)
    assert hydrated.missing.name == "Jane Doe"
    assert hydrated.explanations  # explanations preserved through the round trip


def test_summarize_counts_by_status(conn):
    result = _matching_pair()
    db.upsert_candidates(conn, [result])
    summary = db.summarize(conn)
    assert summary["candidates_by_status"] == {"new": 1}
