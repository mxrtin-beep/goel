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
# adjust without touching scoring logic. Location carries real weight (and
# a harsh same-state-or-not score below) because of simple arithmetic: a
# pool of 1,154 missing persons against 330 unidentified persons is
# 380,820 possible pairs, and sex/age/race alone will coincidentally align
# on plenty of them. Most real matches are local; a cross-state pair
# starts at a real disadvantage unless everything else lines up too.
WEIGHTS = {
    "sex": 0.15,
    "age": 0.15,
    "height": 0.10,
    "race_ethnicity": 0.10,
    "location": 0.30,
    "date": 0.10,
    "distinctive_features": 0.10,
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

    # Sex: hard mismatch is a strong negative signal, not just "no points"
    if m.sex != "unknown" and u.sex != "unknown":
        s = 1.0 if m.sex == u.sex else 0.0
        add("sex", s, f"{m.sex.value} vs {u.sex.value}")

    age_score = _range_overlap_score(m.age_min, m.age_max, u.age_min, u.age_max)
    add("age", age_score, f"age {m.age_min}-{m.age_max} vs {u.age_min}-{u.age_max}")

    height_score = _range_overlap_score(
        m.height_in_min, m.height_in_max, u.height_in_min, u.height_in_max
    )
    add("height", height_score, f"height {m.height_in_min}-{m.height_in_max}in vs {u.height_in_min}-{u.height_in_max}in")

    if m.race_ethnicity and u.race_ethnicity:
        s = 1.0 if m.race_ethnicity.lower() == u.race_ethnicity.lower() else 0.0
        add("race_ethnicity", s, f"{m.race_ethnicity} vs {u.race_ethnicity}")

    if missing.event.state and unidentified.event.state:
        # Same state scores full; different states score low (not zero —
        # people do cross state lines — but low enough that it takes
        # strong agreement elsewhere to still clear a sane threshold).
        s = 1.0 if missing.event.state == unidentified.event.state else 0.05
        add("location", s, f"{missing.event.state} vs {unidentified.event.state}")

    if missing.event.event_date and unidentified.event.event_date:
        # unidentified remains are generally found on/after the missing date,
        # never meaningfully before it
        delta_days = (unidentified.event.event_date - missing.event.event_date).days
        if delta_days < -30:
            s = 0.0
        else:
            years = abs(delta_days) / 365.25
            s = max(0.0, 1.0 - years / 40.0)  # decays over ~40 years
        add("date", s, f"{missing.event.event_date} vs {unidentified.event.event_date} ({delta_days}d)")

    if m.distinctive_features and u.distinctive_features:
        m_text = " ".join(m.distinctive_features).lower()
        u_text = " ".join(u.distinctive_features).lower()
        m_words = set(m_text.split())
        u_words = set(u_text.split())
        overlap = m_words & u_words
        s = min(1.0, len(overlap) / max(1, min(len(m_words), len(u_words))))
        add("distinctive_features", s, f"shared terms: {sorted(overlap) or 'none'}")

    # Normalize by weight actually used, so missing data doesn't silently
    # drag the score down — a pair with 3 fields filled in and full
    # agreement should score close to 1.0, not be capped by weight coverage.
    total = weighted_sum / weight_used if weight_used > 0 else 0.0

    return MatchResult(missing, unidentified, total, explanations)
