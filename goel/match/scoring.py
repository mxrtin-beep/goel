"""
Evidence-weighted structured-attribute scoring.

Still the "dumb but transparent" matcher: a handful of interpretable
per-field contributions, with the reasoning kept alongside the number so a
human reviewer can see *why* two records were flagged.

How a pair is scored (see goel/match/model.py for the statistics):

1. Hard disqualifiers — physically impossible pairs score 0 outright: a
   known sex mismatch, a height gap beyond measurement noise, remains
   found well before the person went missing.
2. Everything else is *evidence*, measured in bits. Agreeing on a field
   earns log2(P(agree | same person) / P(agree | unrelated pair)), so
   agreement on something that happens by chance half the time (both
   male) is worth ~1 bit, while agreement on a narrow weight range or a
   rare hair colour is worth several. A field that disagrees costs bits;
   a missing field contributes nothing.
3. The summed bits are added to a prior ("a random pair is almost never
   the same person", ~ -12 bits for a few thousand missing persons) and
   squashed through a logistic into a 0-1 `total_score` — the estimated
   probability that this pair is a real match, under the model's
   independence assumptions. That's why many fields must agree
   before a pair clears the review threshold, with no hand-tuned
   "at least two discriminating fields" rule needed.

Later upgrades (LLM narrative comparison, face embeddings on postmortem
photos, geocoded distance) plug in as additional evidence terms in
`score_pair` without changing the interface.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from goel.match.model import (
    DATE_SLACK_DAYS,
    DEFAULT_MODEL,
    TOLERANCE,
    PopulationModel,
    bits,
    color_tokens,
    disagree_bits,
    feature_tokens,
    normalize_race,
)
from goel.schema import PersonRecord

# P(fields agree | the two records really are the same person) — i.e. how
# reliable each field is, given that different people fill in sources
# differently, hair gets dyed, weight changes, etc. Lower = a disagreement
# is forgiven more and an agreement is worth less.
RELIABILITY = {
    "sex": 0.99,
    "age": 0.85,
    "height": 0.9,
    "weight": 0.8,
    "race_ethnicity": 0.9,
    "hair_color": 0.75,
    "eye_color": 0.85,
    "date": 0.6,
    "distinctive_features": 0.5,
}


@dataclass
class MatchExplanation:
    field: str
    score: float  # 0-1 similarity of the two values, for display
    reason: str
    bits: float = 0.0  # evidence this field contributed (negative = counts against)


@dataclass
class MatchResult:
    missing: PersonRecord
    unidentified: PersonRecord
    total_score: float  # 0-1, estimated probability the pair is a real match
    explanations: list[MatchExplanation]
    evidence_bits: float = 0.0  # sum of per-field bits, before the prior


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


def score_pair(
    missing: PersonRecord, unidentified: PersonRecord, model: PopulationModel | None = None
) -> MatchResult:
    model = model or DEFAULT_MODEL
    explanations: list[MatchExplanation] = []
    total_bits = 0.0

    def add(field_name: str, similarity: float, evidence_bits: float, reason: str):
        nonlocal total_bits
        total_bits += evidence_bits
        explanations.append(MatchExplanation(field_name, similarity, reason, evidence_bits))

    def result(score: float) -> MatchResult:
        return MatchResult(missing, unidentified, score, explanations, total_bits)

    m, u = missing.physical, unidentified.physical

    # Sex: a known mismatch is physically impossible for the same person
    # — a hard disqualify, not a weak negative. goel/match/pipeline.py
    # relies on this to skip known-mismatched pairs before scoring at all.
    # Agreement, by contrast, is worth only the ~1 bit a coin flip gives.
    if m.sex != "unknown" and u.sex != "unknown":
        if m.sex != u.sex:
            explanations.append(MatchExplanation("sex", 0.0, f"{m.sex.value} vs {u.sex.value}"))
            return result(0.0)
        add("sex", 1.0, bits(RELIABILITY["sex"], model.sex_p(m.sex.value)), f"{m.sex.value} vs {u.sex.value}")

    def range_evidence(field_name, lo_a, hi_a, lo_b, hi_b, unit, similarity):
        if None in (lo_a, hi_a, lo_b, hi_b):
            return
        gap = max(lo_a - hi_b, lo_b - hi_a, 0)
        # P(coincide) uses the narrower of the two ranges' view of the
        # population: an unusually narrow range on either side is
        # strong evidence if the other side lands inside it.
        p = min(
            model.interval_p(field_name, lo_a, hi_a),
            model.interval_p(field_name, lo_b, hi_b),
        )
        rel = RELIABILITY[field_name]
        agrees = gap <= TOLERANCE[field_name]
        ev = bits(rel, p) if agrees else disagree_bits(rel, p)
        add(field_name, similarity, ev, f"{field_name} {lo_a}-{hi_a}{unit} vs {lo_b}-{hi_b}{unit}")

    range_evidence(
        "age", m.age_min, m.age_max, u.age_min, u.age_max, "",
        _range_overlap_score(m.age_min, m.age_max, u.age_min, u.age_max) or 0.0,
    )

    # A height gap this large isn't "a mismatch on one field among
    # several" — it's physically impossible for the same person, same as
    # a sex mismatch. History: originally 12in (an infant missing in 1986,
    # 26in, scored 0.65 against adult remains 62-68in); lowered to 4in on
    # 2026-12-10 after a reviewer flagged real false positives with 6in
    # and 7.5in gaps. A forensic height *estimate* is often already a
    # multi-inch range; a missing person's reported height is a precise
    # value, so a gap beyond 4in past the compared range's edge is a real
    # mismatch, not estimation noise.
    HEIGHT_GAP_DISQUALIFY_IN = 4
    if None not in (m.height_in_min, m.height_in_max, u.height_in_min, u.height_in_max):
        gap = max(m.height_in_min - u.height_in_max, u.height_in_min - m.height_in_max, 0)
        if gap > HEIGHT_GAP_DISQUALIFY_IN:
            return result(0.0)
    range_evidence(
        "height", m.height_in_min, m.height_in_max, u.height_in_min, u.height_in_max, "in",
        _range_overlap_score(m.height_in_min, m.height_in_max, u.height_in_min, u.height_in_max) or 0.0,
    )
    range_evidence(
        "weight", m.weight_lb_min, m.weight_lb_max, u.weight_lb_min, u.weight_lb_max, "lb",
        _range_overlap_score(m.weight_lb_min, m.weight_lb_max, u.weight_lb_min, u.weight_lb_max) or 0.0,
    )

    m_race, u_race = normalize_race(m.race_ethnicity), normalize_race(u.race_ethnicity)
    if m_race and u_race:
        rel = RELIABILITY["race_ethnicity"]
        if m_race == u_race:
            ev, sim = bits(rel, model.race_p(m_race)), 1.0
        else:
            ev, sim = disagree_bits(rel, model.race_p_any()), 0.0
        add("race_ethnicity", sim, ev, f"{m.race_ethnicity} vs {u.race_ethnicity}")

    for kind, a, b in (("hair", m.hair_color, u.hair_color), ("eye", m.eye_color, u.eye_color)):
        a_tokens, b_tokens = color_tokens(a), color_tokens(b)
        if not a_tokens or not b_tokens:
            continue
        rel = RELIABILITY[f"{kind}_color"]
        shared = a_tokens & b_tokens
        if shared:
            # Credit the most common shared word — the least informative
            # reading of an ambiguous "Brown/Gray" vs "Gray" overlap.
            p = max(model.color_p(kind, t) for t in shared)
            ev = bits(rel, p)
        else:
            ev = disagree_bits(rel, model.color_p_any(kind))
        add(f"{kind}_color", _word_overlap_score(a, b), ev, f"{a} vs {b}")

    # A buffer of a month, not zero: an estimated/rounded date on either
    # side can land a few days off, but remains found a full season or
    # more before the person was reported missing is as impossible as a
    # sex or height mismatch (found via a reviewer-flagged false positive
    # on 2026-12-10: missing 1992, remains found 1988).
    if missing.event.event_date and unidentified.event.event_date:
        delta_days = (unidentified.event.event_date - missing.event.event_date).days
        if delta_days < -DATE_SLACK_DAYS:
            explanations.append(
                MatchExplanation(
                    "date", 0.0,
                    f"{missing.event.event_date} vs {unidentified.event.event_date} ({delta_days}d) "
                    "— remains found well before the missing date",
                )
            )
            return result(0.0)
        years = abs(delta_days) / 365.25
        p = model.date_p(missing.event.event_date.toordinal(), unidentified.event.event_date.toordinal())
        add(
            "date", max(0.0, 1.0 - years / 40.0), bits(RELIABILITY["date"], p),
            f"{missing.event.event_date} vs {unidentified.event.event_date} ({delta_days}d)",
        )

    # Distinctive features are free text and absence of a mention isn't a
    # contradiction, so shared rare terms only ever add evidence.
    m_feat, u_feat = feature_tokens(m.distinctive_features), feature_tokens(u.distinctive_features)
    if m_feat and u_feat:
        shared = m_feat & u_feat
        ev = max(0.0, bits(RELIABILITY["distinctive_features"], min(model.feature_p(t) for t in shared))) if shared else 0.0
        if shared:
            add("distinctive_features", _word_overlap_score(" ".join(m.distinctive_features), " ".join(u.distinctive_features)),
                ev, f"shared terms: {sorted(shared)}")

    return result(posterior(total_bits, model))


def posterior(evidence_bits: float, model: PopulationModel) -> float:
    """Logistic of (prior + evidence) log2-odds: P(same person | evidence)."""
    z = (model.prior_bits + evidence_bits) * math.log(2)
    return 1.0 / (1.0 + math.exp(-z)) if z > -700 else 0.0
