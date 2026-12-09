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


def test_known_sex_mismatch_disqualifies_the_pair_even_with_strong_other_evidence():
    """A known sex mismatch is physically impossible for the same person
    — same category of hard disqualify as a grossly-mismatched height —
    not just one weak sub-score among several that overwhelming
    agreement elsewhere could outweigh. This also means
    goel/match/pipeline.py can safely skip known-mismatched pairs
    entirely before calling score_pair, rather than scoring every pair
    and discarding the ones that land at 0 — that bucketing is only
    correct because this is a hard disqualify, so don't relax this
    without revisiting that pipeline optimization too."""
    m = make_record(
        RecordType.MISSING,
        sex=Sex.MALE,
        age_min=30, age_max=30,
        height_in_min=70, height_in_max=70,
        weight_lb_min=180, weight_lb_max=180,
        race_ethnicity="White",
        hair_color="Brown",
        eye_color="Blue",
    )
    u = make_record(
        RecordType.UNIDENTIFIED,
        sex=Sex.FEMALE,
        age_min=30, age_max=30,
        height_in_min=70, height_in_max=70,
        weight_lb_min=180, weight_lb_max=180,
        race_ethnicity="White",
        hair_color="Brown",
        eye_color="Blue",
    )
    result = score_pair(m, u)
    assert result.total_score == 0.0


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


def test_sex_race_and_location_alone_do_not_produce_a_high_score():
    # Regression test: found via a real end-to-end run against CA DOJ data
    # where most missing-person records aren't enriched with a detail page
    # yet, so age/height/weight/date are all still unknown. Before this
    # fix, score_pair normalized by weight actually used, so a pair with
    # only sex+race+location filled in (all low-cardinality fields that
    # coincide often on their own — 2 sexes, a handful of race categories,
    # one state) scored a perfect 1.00, identical to a pair that had
    # actually been checked against age/height/weight/date and passed.
    def record(record_type):
        return PersonRecord(
            source="test", source_case_id="1", record_type=record_type,
            physical=PhysicalDescription(sex=Sex.FEMALE, race_ethnicity="White"),
            event=CaseEvent(state="CA"),
        )

    result = score_pair(record(RecordType.MISSING), record(RecordType.UNIDENTIFIED))
    assert result.total_score == 0.0


def test_grossly_different_height_disqualifies_the_pair():
    # Regression test: found via a real end-to-end run — an infant missing
    # in 1986 (26in/22lb) scored 0.65 against adult skeletal remains
    # (62-68in) because height is only weighted 0.07, letting
    # location+sex+date carry a physically impossible pair over threshold.
    m = make_record(RecordType.MISSING, sex=Sex.MALE, height_in_min=26, height_in_max=26)
    u = make_record(RecordType.UNIDENTIFIED, sex=Sex.MALE, height_in_min=62, height_in_max=68)
    result = score_pair(m, u)
    assert result.total_score == 0.0


def test_location_is_the_single_largest_weight():
    from goel.match.scoring import WEIGHTS

    assert WEIGHTS["location"] == max(WEIGHTS.values())


def test_weight_is_scored_as_a_range_overlap():
    m = make_record(RecordType.MISSING, weight_lb_min=150, weight_lb_max=160)
    u = make_record(RecordType.UNIDENTIFIED, weight_lb_min=155, weight_lb_max=165)
    result = score_pair(m, u)
    weight_exp = next(e for e in result.explanations if e.field == "weight")
    assert weight_exp.score > 0.5

    far_u = make_record(RecordType.UNIDENTIFIED, weight_lb_min=250, weight_lb_max=260)
    far_result = score_pair(m, far_u)
    far_exp = next(e for e in far_result.explanations if e.field == "weight")
    assert far_exp.score == 0.0


def test_hair_and_eye_color_use_lenient_word_overlap():
    m = make_record(RecordType.MISSING, hair_color="Brown", eye_color="Blue")
    exact = make_record(RecordType.UNIDENTIFIED, hair_color="Brown", eye_color="Blue")
    result = score_pair(m, exact)
    hair_exp = next(e for e in result.explanations if e.field == "hair_color")
    eye_exp = next(e for e in result.explanations if e.field == "eye_color")
    assert hair_exp.score == 1.0
    assert eye_exp.score == 1.0

    # multi-word source value ("BLOND OR STRAWBERRY") still credits a
    # shared word rather than failing an exact-string match
    messy = make_record(RecordType.UNIDENTIFIED, hair_color="BLOND OR BROWN", eye_color="Green")
    messy_result = score_pair(m, messy)
    messy_hair = next(e for e in messy_result.explanations if e.field == "hair_color")
    messy_eye = next(e for e in messy_result.explanations if e.field == "eye_color")
    assert messy_hair.score > 0.0  # "brown" is shared
    assert messy_eye.score == 0.0  # no shared words at all


def test_hair_and_eye_color_absent_on_either_side_are_excluded_not_zero():
    m = make_record(RecordType.MISSING, hair_color="Brown")
    u = make_record(RecordType.UNIDENTIFIED)  # no hair_color at all
    result = score_pair(m, u)
    assert "hair_color" not in {e.field for e in result.explanations}
