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
    assert result.explanations == []
    assert result.evidence_bits == 0.0
    assert result.total_score < 0.001  # only the prior: no evidence either way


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
    assert result.evidence_bits > 5
    assert result.total_score > score_pair(
        make_record(RecordType.MISSING, sex=Sex.MALE), make_record(RecordType.UNIDENTIFIED, sex=Sex.MALE)
    ).total_score * 20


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
    assert result.total_score == 0.0  # hard disqualify, not just a zeroed sub-score


def test_remains_found_well_before_the_missing_date_disqualifies_the_pair_even_with_strong_other_evidence():
    # Regression test for a real false positive a human reviewer flagged
    # on 2026-12-10: ca_doj_missing:920720193 (missing 1992-04-30) vs
    # orange_county_unidentified:88-04645-AK (remains found 1988-09-04,
    # almost 4 years *before* the missing date) scored a perfect 1.00 on
    # sex/height/weight/race/hair/eye alone — physically impossible
    # chronology that a soft zeroed "date" sub-score couldn't outweigh.
    m = make_record(
        RecordType.MISSING, sex=Sex.MALE,
        height_in_min=65, height_in_max=65, weight_lb_min=140, weight_lb_max=140,
        race_ethnicity="Hispanic", hair_color="Brown", eye_color="Brown",
    )
    m.event.event_date = date(1992, 4, 30)
    u = make_record(
        RecordType.UNIDENTIFIED, sex=Sex.MALE,
        height_in_min=65, height_in_max=65, weight_lb_min=140, weight_lb_max=140,
        race_ethnicity="Hispanic", hair_color="Brown", eye_color="Brown",
    )
    u.event.event_date = date(1988, 9, 4)
    result = score_pair(m, u)
    assert result.total_score == 0.0


def test_sex_and_race_alone_do_not_produce_a_high_score():
    # Regression test: found via a real end-to-end run against CA DOJ data
    # where most missing-person records aren't enriched with a detail page
    # yet, so age/height/weight/date are all still unknown. Before this
    # fix, score_pair normalized by weight actually used, so a pair with
    # only sex+race filled in (both low-cardinality fields that coincide
    # often on their own — 2 sexes, a handful of race categories) scored a
    # perfect 1.00, identical to a pair that had actually been checked
    # against age/height/weight/date and passed. (This test used to
    # include a "location" field too — removed 2026-12-09 since every
    # active source is California-only, so it never discriminated
    # anything; see WEIGHTS's comment in scoring.py.)
    def record(record_type):
        return PersonRecord(
            source="test", source_case_id="1", record_type=record_type,
            physical=PhysicalDescription(sex=Sex.FEMALE, race_ethnicity="White"),
            event=CaseEvent(state="CA"),
        )

    result = score_pair(record(RecordType.MISSING), record(RecordType.UNIDENTIFIED))
    assert result.total_score < 0.05  # far below the 0.65 review threshold


def test_a_single_coincidental_weight_match_does_not_produce_a_high_score():
    # Regression test for two real false positives a human reviewer
    # flagged on 2026-12-09, both scoring 1.00 on sex/weight/race/hair/
    # eye alone with a single coincidental exact-weight match (a common
    # round number, not meaningfully distinguishing) as their only real
    # discriminating evidence — and later confirmed physically impossible
    # by chronology visible on the source sites that this project doesn't
    # reliably capture as structured, checkable data. Reconstructed here
    # with the shape of one of them (sex/weight/race/hair/eye agreement,
    # nothing else): must not score as if it had passed a real physical
    # check, since weight is the only discriminating field and one alone
    # isn't enough — see scoring.py's WEIGHTS-normalization comment.
    m = make_record(
        RecordType.MISSING, sex=Sex.FEMALE, weight_lb_min=130, weight_lb_max=130,
        race_ethnicity="White", hair_color="Brown", eye_color="Brown",
    )
    u = make_record(
        RecordType.UNIDENTIFIED, sex=Sex.FEMALE, weight_lb_min=130, weight_lb_max=130,
        race_ethnicity="White", hair_color="Brown", eye_color="Brown",
    )
    result = score_pair(m, u)
    assert result.total_score < 0.05  # far below the 0.65 review threshold


def test_grossly_different_height_disqualifies_the_pair():
    # Regression test: found via a real end-to-end run — an infant missing
    # in 1986 (26in/22lb) scored 0.65 against adult skeletal remains
    # (62-68in) because height is only weighted 0.07, letting
    # location+sex+date carry a physically impossible pair over threshold.
    m = make_record(RecordType.MISSING, sex=Sex.MALE, height_in_min=26, height_in_max=26)
    u = make_record(RecordType.UNIDENTIFIED, sex=Sex.MALE, height_in_min=62, height_in_max=68)
    result = score_pair(m, u)
    assert result.total_score == 0.0


def test_a_moderate_but_real_height_gap_also_disqualifies_the_pair():
    # Regression test for two real false positives a human reviewer
    # flagged on 2026-12-10, both still scoring 1.00 under the old 12in
    # threshold since a single zeroed 0.07-weighted height sub-score
    # couldn't outweigh strong agreement elsewhere:
    # - missing 5'9" (69in) vs remains 4'9"-5'3" (57-63in): 6in gap
    # - missing 6'0" (72in) vs remains 5'3.5"-5'4.5" (63.5-64.5in): 7.5in gap
    m1 = make_record(
        RecordType.MISSING, sex=Sex.MALE, height_in_min=69, height_in_max=69,
        weight_lb_min=160, weight_lb_max=160, race_ethnicity="White",
    )
    u1 = make_record(
        RecordType.UNIDENTIFIED, sex=Sex.MALE, height_in_min=57, height_in_max=63,
        weight_lb_min=160, weight_lb_max=160, race_ethnicity="White",
    )
    assert score_pair(m1, u1).total_score == 0.0

    m2 = make_record(
        RecordType.MISSING, sex=Sex.MALE, height_in_min=72, height_in_max=72,
        weight_lb_min=170, weight_lb_max=170, race_ethnicity="White",
    )
    u2 = make_record(
        RecordType.UNIDENTIFIED, sex=Sex.MALE, height_in_min=63, height_in_max=65,
        weight_lb_min=170, weight_lb_max=170, race_ethnicity="White",
    )
    assert score_pair(m2, u2).total_score == 0.0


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


def _male(record_type, **kw):
    return make_record(record_type, sex=Sex.MALE, **kw)


def test_agreeing_on_a_common_value_is_worth_less_than_a_rare_one():
    # Both-male is close to a coin flip; sharing a rare hair colour isn't.
    both_male = score_pair(_male(RecordType.MISSING), _male(RecordType.UNIDENTIFIED))
    sex_bits = both_male.explanations[0].bits
    assert 0 < sex_bits < 1.5

    common = score_pair(
        make_record(RecordType.MISSING, hair_color="Brown"),
        make_record(RecordType.UNIDENTIFIED, hair_color="Brown"),
    )
    rare = score_pair(
        make_record(RecordType.MISSING, hair_color="Red"),
        make_record(RecordType.UNIDENTIFIED, hair_color="Red"),
    )
    assert rare.evidence_bits > common.evidence_bits > 0


def test_narrow_ranges_are_stronger_evidence_than_wide_ones():
    narrow = score_pair(
        make_record(RecordType.MISSING, weight_lb_min=150, weight_lb_max=152),
        make_record(RecordType.UNIDENTIFIED, weight_lb_min=150, weight_lb_max=152),
    )
    wide = score_pair(
        make_record(RecordType.MISSING, weight_lb_min=100, weight_lb_max=220),
        make_record(RecordType.UNIDENTIFIED, weight_lb_min=100, weight_lb_max=220),
    )
    assert narrow.evidence_bits > wide.evidence_bits


def test_a_disagreement_costs_evidence():
    agree = score_pair(
        make_record(RecordType.MISSING, age_min=30, age_max=32),
        make_record(RecordType.UNIDENTIFIED, age_min=30, age_max=32),
    )
    disagree = score_pair(
        make_record(RecordType.MISSING, age_min=30, age_max=32),
        make_record(RecordType.UNIDENTIFIED, age_min=60, age_max=65),
    )
    assert agree.evidence_bits > 0 > disagree.evidence_bits


def test_race_synonyms_agree():
    result = score_pair(
        make_record(RecordType.MISSING, race_ethnicity="White"),
        make_record(RecordType.UNIDENTIFIED, race_ethnicity="CAUCASIAN"),
    )
    assert result.evidence_bits > 0


def test_many_independent_agreements_clear_the_review_threshold():
    kw = dict(
        sex=Sex.MALE, age_min=34, age_max=36, height_in_min=74, height_in_max=75,
        weight_lb_min=205, weight_lb_max=210, race_ethnicity="Black",
        hair_color="Red", eye_color="Green",
    )
    result = score_pair(make_record(RecordType.MISSING, **kw), make_record(RecordType.UNIDENTIFIED, **kw))
    assert result.total_score >= 0.65


def test_fitted_model_discounts_the_majority_value():
    from goel.match.model import PopulationModel

    # A population that is ~all male makes "both male" nearly worthless;
    # a balanced one makes it worth about a bit.
    skewed = PopulationModel([_male(RecordType.MISSING) for _ in range(200)])
    balanced = PopulationModel(
        [make_record(RecordType.MISSING, sex=Sex.MALE) for _ in range(100)]
        + [make_record(RecordType.MISSING, sex=Sex.FEMALE) for _ in range(100)]
    )
    m, u = _male(RecordType.MISSING), _male(RecordType.UNIDENTIFIED)
    assert score_pair(m, u, skewed).evidence_bits < score_pair(m, u, balanced).evidence_bits
