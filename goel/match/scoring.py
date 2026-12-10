"""
Structured-attribute similarity scoring.

This is deliberately the "dumb but transparent" v1 matcher: a handful of
interpretable sub-scores combined into one 0-1 score, with the reasoning
kept alongside the number. A human reviewer should always be able to see
*why* two records were flagged, not just a black-box confidence.

Later upgrades (LLM narrative comparison, face embeddings on postmortem
photos, geocoded distance instead of state-equality) plug in as additional
sub-scores in `score_pair` without changing the interface.
"""

from __future__ import annotations

from dataclasses import dataclass

from goel.schema import PersonRecord

# Tunable weights. Kept as a flat dict so they're easy to reason about and
# adjust without touching scoring logic.
#
# There used to be a "location" field here (same-state scores full,
# cross-state scores low) justified by exactly the reasoning this comment
# used to give — but every active source is California-only (see
# config/sources.json's 2026-12-01 scope narrowing), so every single pair
# scored "CA vs CA" for free: a fixed 1.0 contributing nothing
# discriminating, yet weighted at 0.28 — the single largest field. Removed
# 2026-12-09 rather than kept as dead weight; if multi-state sources are
# ever revisited, bring it back then, when state actually varies.
WEIGHTS = {
    "sex": 0.14,
    "age": 0.13,
    "height": 0.07,
    "weight": 0.05,
    "race_ethnicity": 0.08,
    "date": 0.08,
    "distinctive_features": 0.08,
    "hair_color": 0.05,
    "eye_color": 0.04,
}


@dataclass
class MatchExplanation:
    field: str
    score: float  # 0-1
    reason: str


@dataclass
class MatchResult:
    missing: PersonRecord
    unidentified: PersonRecord
    total_score: float
    explanations: list[MatchExplanation]


def _range_overlap_score(a_min, a_max, b_min, b_max) -> float | None:
    """1.0 for full overlap, 0.0 for no overlap, None if data missing."""
    if None in (a_min, a_max, b_min, b_max):
        return None
    if a_max < b_min or b_max < a_min:
        return 0.0
    overlap = min(a_max, b_max) - max(a_min, b_min)
    span = max(a_max, b_max) - min(a_min, b_min)
    return 1.0 if span == 0 else min(1.0, overlap / span + 0.5)


def _word_overlap_score(text_a: str, text_b: str) -> float:
    """Fraction of the shorter text's words also present in the longer
    one — lenient on purpose (word order, extra words, "BLOND OR
    STRAWBERRY" vs "Blonde" sharing nothing is a known miss), since this
    is free-text filled in by different people in different formats, not
    a controlled vocabulary."""
    a_words = set(text_a.lower().split())
    b_words = set(text_b.lower().split())
    if not a_words or not b_words:
        return 0.0
    overlap = a_words & b_words
    return min(1.0, len(overlap) / max(1, min(len(a_words), len(b_words))))


def score_pair(missing: PersonRecord, unidentified: PersonRecord) -> MatchResult:
    explanations: list[MatchExplanation] = []
    weighted_sum = 0.0
    weight_used = 0.0

    def add(field_name: str, sub_score: float | None, reason: str):
        nonlocal weighted_sum, weight_used
        if sub_score is None:
            return
        w = WEIGHTS[field_name]
        weighted_sum += w * sub_score
        weight_used += w
        explanations.append(MatchExplanation(field_name, sub_score, reason))

    m, u = missing.physical, unidentified.physical

    # Sex: a known mismatch is physically impossible for the same
    # person — same category of hard disqualify as the height-gap check
    # below, not just a weak negative sub-score. (It used to be scored
    # as 0 and left in the weighted sum, which is inconsistent with that
    # stated reasoning — fixed 2026-12-09, see
    # test_known_sex_mismatch_disqualifies_the_pair.) This also means
    # goel/match/pipeline.py can safely skip known-mismatched pairs
    # before calling score_pair at all, which is where the real
    # performance win is: it's what makes pairs provably unscoreable,
    # not just unlikely to score well.
    if m.sex != "unknown" and u.sex != "unknown":
        if m.sex != u.sex:
            explanations.append(MatchExplanation("sex", 0.0, f"{m.sex.value} vs {u.sex.value}"))
            return MatchResult(missing, unidentified, 0.0, explanations)
        add("sex", 1.0, f"{m.sex.value} vs {u.sex.value}")

    age_score = _range_overlap_score(m.age_min, m.age_max, u.age_min, u.age_max)
    add("age", age_score, f"age {m.age_min}-{m.age_max} vs {u.age_min}-{u.age_max}")

    height_score = _range_overlap_score(
        m.height_in_min, m.height_in_max, u.height_in_min, u.height_in_max
    )
    add("height", height_score, f"height {m.height_in_min}-{m.height_in_max}in vs {u.height_in_min}-{u.height_in_max}in")

    # A gap this large isn't "a mismatch on one sub-score among several"
    # — it's physically impossible for the same person, same as a sex
    # mismatch. Originally 12in (an infant missing in 1986, 26in, scored
    # 0.65 against adult remains 62-68in because height is only weighted
    # 0.07) — lowered to 4in on 2026-12-10 after a human reviewer flagged
    # two more real false positives that 12in was too loose to catch: a
    # 6in gap (missing 69in vs remains 57-63in) and a 7.5in gap (missing
    # 72in vs remains 63.5-64.5in), both still scoring 1.00 since a
    # single zeroed 0.07-weighted sub-score couldn't outweigh agreement
    # elsewhere. A forensic height *estimate* is often already given as a
    # multi-inch range (absorbing real measurement uncertainty on its
    # own); a missing person's reported height is a precise, not
    # estimated, value, so a gap beyond 4in past the compared range's
    # edge is a real mismatch, not estimation noise.
    HEIGHT_GAP_DISQUALIFY_IN = 4
    if None not in (m.height_in_min, m.height_in_max, u.height_in_min, u.height_in_max):
        gap = max(m.height_in_min - u.height_in_max, u.height_in_min - m.height_in_max, 0)
        if gap > HEIGHT_GAP_DISQUALIFY_IN:
            return MatchResult(missing, unidentified, 0.0, explanations)

    weight_score = _range_overlap_score(m.weight_lb_min, m.weight_lb_max, u.weight_lb_min, u.weight_lb_max)
    add("weight", weight_score, f"weight {m.weight_lb_min}-{m.weight_lb_max}lb vs {u.weight_lb_min}-{u.weight_lb_max}lb")

    if m.race_ethnicity and u.race_ethnicity:
        s = 1.0 if m.race_ethnicity.lower() == u.race_ethnicity.lower() else 0.0
        add("race_ethnicity", s, f"{m.race_ethnicity} vs {u.race_ethnicity}")

    if m.hair_color and u.hair_color:
        s = _word_overlap_score(m.hair_color, u.hair_color)
        add("hair_color", s, f"{m.hair_color} vs {u.hair_color}")

    if m.eye_color and u.eye_color:
        s = _word_overlap_score(m.eye_color, u.eye_color)
        add("eye_color", s, f"{m.eye_color} vs {u.eye_color}")

    # A buffer of a month, not zero: an estimated/rounded date on either
    # side can land a few days to either side of the true one, but
    # remains discovered a full season or more before someone was ever
    # reported missing is the same category of impossible as a sex or
    # height mismatch, not a weak negative sub-score to be outweighed by
    # agreement elsewhere. Found via a real reviewer-flagged false
    # positive on 2026-12-10 (missing 1992, remains found 1988) that
    # still scored 1.00 on sex/height/weight/race/hair/eye alone.
    DATE_ORDER_DISQUALIFY_DAYS = 30
    if missing.event.event_date and unidentified.event.event_date:
        delta_days = (unidentified.event.event_date - missing.event.event_date).days
        if delta_days < -DATE_ORDER_DISQUALIFY_DAYS:
            explanations.append(
                MatchExplanation(
                    "date", 0.0,
                    f"{missing.event.event_date} vs {unidentified.event.event_date} ({delta_days}d) "
                    "— remains found well before the missing date",
                )
            )
            return MatchResult(missing, unidentified, 0.0, explanations)
        years = abs(delta_days) / 365.25
        s = max(0.0, 1.0 - years / 40.0)  # decays over ~40 years
        add("date", s, f"{missing.event.event_date} vs {unidentified.event.event_date} ({delta_days}d)")

    if m.distinctive_features and u.distinctive_features:
        m_text = " ".join(m.distinctive_features)
        u_text = " ".join(u.distinctive_features)
        s = _word_overlap_score(m_text, u_text)
        overlap = set(m_text.lower().split()) & set(u_text.lower().split())
        add("distinctive_features", s, f"shared terms: {sorted(overlap) or 'none'}")

    # Normalize by weight actually used, so missing data doesn't silently
    # drag the score down — a pair with several fields filled in and full
    # agreement should score close to 1.0, not be capped by weight coverage.
    # But normalization alone isn't enough: sex/race are low-cardinality
    # fields (2 sexes, a handful of race categories) that coincide often
    # on their own. A pair where those are the *only* evidence (e.g. a
    # missing-person record whose detail page hasn't been enriched yet,
    # so age/height/weight/date are all still unknown) must not score as
    # if it had been checked against the discriminating fields and
    # passed — it simply hasn't been checked.
    #
    # One discriminating field isn't enough either — found via two real
    # false-positive matches flagged by a human reviewer on 2026-12-09,
    # both scoring 1.00 on sex/weight/race/hair/eye alone with a single
    # coincidental exact-weight match (130lb and 190lb — common round
    # numbers, not meaningfully distinguishing) as their only age/height/
    # weight/date evidence. Both were later confirmed impossible by
    # chronology the reviewer could see on the source sites (a missing
    # person reported missing *after* the unidentified remains were
    # found) that this project doesn't reliably capture as structured
    # data to check automatically. Requiring at least two independent
    # discriminating fields — not sex/race/hair/eye agreeing alongside a
    # single common number — is a blunter instrument than fixing the
    # chronology check directly, but doesn't depend on data this project
    # doesn't consistently have, and both false positives disappear
    # under it; see test_a_single_coincidental_weight_match_does_not_
    # produce_a_high_score in tests/test_scoring.py for a reconstruction
    # of one of them.
    discriminating_fields = {"age", "height", "weight", "date"}
    discriminating_evidence_count = sum(1 for e in explanations if e.field in discriminating_fields)
    if weight_used <= 0 or discriminating_evidence_count < 2:
        total = 0.0
    else:
        total = weighted_sum / weight_used

    return MatchResult(missing, unidentified, total, explanations)
