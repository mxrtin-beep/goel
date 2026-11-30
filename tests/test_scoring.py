from datetime import date

from goel.match.scoring import score_pair
from goel.schema import CaseEvent, PersonRecord, PhysicalDescription, RecordType, Sex


def make_record(record_type, **physical_kwargs) -> PersonRecord:
    return PersonRecord(
        source="test",
        source_case_id="1",
        record_type=record_type,
        physical=PhysicalDescription(**physical_kwargs),
        event=CaseEvent(),
    )


def test_sex_mismatch_scores_zero_on_that_field():
    m = make_record(RecordType.MISSING, sex=Sex.MALE)
    u = make_record(RecordType.UNIDENTIFIED, sex=Sex.FEMALE)
    result = score_pair(m, u)
    sex_exp = next(e for e in result.explanations if e.field == "sex")
    assert sex_exp.score == 0.0


def test_missing_data_does_not_crash_and_is_excluded_from_score():
    m = make_record(RecordType.MISSING)  # nothing filled in
    u = make_record(RecordType.UNIDENTIFIED)
    result = score_pair(m, u)
    assert result.total_score == 0.0
    assert result.explanations == []


def test_strong_overlap_scores_high():
    m = make_record(
        RecordType.MISSING,
        sex=Sex.MALE,
        age_min=25,
        age_max=30,
        height_in_min=70,
        height_in_max=72,
        race_ethnicity="White",
    )
    u = make_record(
        RecordType.UNIDENTIFIED,
        sex=Sex.MALE,
        age_min=26,
        age_max=32,
        height_in_min=69,
        height_in_max=71,
        race_ethnicity="White",
    )
    result = score_pair(m, u)
    assert result.total_score > 0.8


def test_date_ordering_penalizes_remains_found_before_disappearance():
    m = PersonRecord(
        source="test", source_case_id="1", record_type=RecordType.MISSING,
        physical=PhysicalDescription(),
        event=CaseEvent(event_date=date(2000, 1, 1)),
    )
    u = PersonRecord(
        source="test", source_case_id="2", record_type=RecordType.UNIDENTIFIED,
        physical=PhysicalDescription(),
        event=CaseEvent(event_date=date(1990, 1, 1)),
    )
    result = score_pair(m, u)
    date_exp = next(e for e in result.explanations if e.field == "date")
    assert date_exp.score == 0.0


def test_cross_state_pair_scores_much_lower_than_an_otherwise_identical_same_state_pair():
    # The whole reason location carries real weight (see scoring.py's
    # WEIGHTS comment): with thousands of records on each side, sex/age/
    # race alone coincide often enough that a weak cross-state pair must
    # not casually clear the same bar as a same-state one.
    def record(record_type, state):
        return PersonRecord(
            source="test", source_case_id=state, record_type=record_type,
            physical=PhysicalDescription(sex=Sex.MALE, age_min=30, age_max=35, race_ethnicity="White"),
            event=CaseEvent(state=state),
        )

    same_state = score_pair(record(RecordType.MISSING, "TX"), record(RecordType.UNIDENTIFIED, "TX"))
    diff_state = score_pair(record(RecordType.MISSING, "TX"), record(RecordType.UNIDENTIFIED, "OR"))

    assert same_state.total_score > diff_state.total_score
    assert diff_state.total_score < 0.65  # below the default min_score threshold on its own


def test_location_is_the_single_largest_weight():
    from goel.match.scoring import WEIGHTS

    assert WEIGHTS["location"] == max(WEIGHTS.values())
