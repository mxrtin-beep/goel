from pathlib import Path

from goel.ingest.base import JsonFileAdapter
from goel.match.pipeline import find_candidates
from goel.schema import CaseEvent, PersonRecord, PhysicalDescription, RecordType, Sex

SAMPLE_PATH = Path(__file__).parent.parent / "data" / "sample" / "records.json"


def test_pipeline_finds_the_planted_match_and_nothing_else():
    # min_score matches config/sources.json's real default (0.65), not an
    # arbitrarily looser one — at 0.5, MP-0001 also weakly clears the bar
    # against UP-9002 (mismatched age and height, agreeing only on sex/
    # race/a so-so date gap), which the real default threshold correctly
    # excludes; using the real default here keeps this test representative
    # of actual behavior rather than testing against a threshold nothing
    # production uses.
    records = JsonFileAdapter(SAMPLE_PATH, source_name="sample").load()
    results = find_candidates(records, min_score=0.65)
    assert len(results) == 1
    assert results[0].missing.source_case_id == "MP-0001"
    assert results[0].unidentified.source_case_id == "UP-9001"


def _record(record_type, case_id, **physical_kwargs) -> PersonRecord:
    return PersonRecord(
        source="test",
        source_case_id=case_id,
        record_type=record_type,
        physical=PhysicalDescription(**physical_kwargs),
        event=CaseEvent(),
    )


def test_sex_bucketing_never_drops_an_unknown_sex_record_from_either_side():
    """goel/match/pipeline.py's sex-bucketing optimization (added
    2026-12-09, see goel/match/scoring.py's hard sex-mismatch
    disqualify) must still compare a record with unknown sex against
    everything on the other side, in both directions — it's only
    known-vs-known mismatches that are safe to skip before scoring."""
    strong_physical = dict(
        age_min=40, age_max=40, height_in_min=70, height_in_max=70,
        weight_lb_min=180, weight_lb_max=180, race_ethnicity="White",
    )
    missing_unknown_sex = _record(RecordType.MISSING, "MP-unknown-sex", sex=Sex.UNKNOWN, **strong_physical)
    up_female = _record(RecordType.UNIDENTIFIED, "UP-female", sex=Sex.FEMALE, **strong_physical)
    missing_male = _record(RecordType.MISSING, "MP-male", sex=Sex.MALE, **strong_physical)
    up_unknown_sex = _record(RecordType.UNIDENTIFIED, "UP-unknown-sex", sex=Sex.UNKNOWN, **strong_physical)

    records = [missing_unknown_sex, up_female, missing_male, up_unknown_sex]
    results = find_candidates(records, min_score=0.5)
    pairs = {(r.missing.source_case_id, r.unidentified.source_case_id) for r in results}

    assert ("MP-unknown-sex", "UP-female") in pairs
    assert ("MP-male", "UP-unknown-sex") in pairs
