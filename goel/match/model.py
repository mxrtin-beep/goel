"""
Population statistics for evidence-weighted matching.

The idea (Fellegi-Sunter record linkage, "weight of evidence"): agreeing on
a field is only informative to the degree it would be a *coincidence*
between two unrelated people. Two records both being male is barely
evidence (about half of all pairs agree), two records agreeing on a narrow
weight range or a rare hair colour is much stronger. So for every field we
estimate

    p_coincide = P(a random, unrelated pair agrees on this field)

from the records actually in the database, and score agreement as

    bits = log2( P(agree | same person) / p_coincide )

and disagreement as log2( P(disagree | same) / (1 - p_coincide) ). Bits
across independent fields simply add. Fields that are missing contribute
nothing, so sparse records are never dragged up or down by absence.

Small or empty databases fall back to hand-written priors via additive
smoothing, so scoring is well-defined (and stable) even with a handful of
records.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter

from goel.schema import PersonRecord, RecordType

# Pseudo-count of "prior" observations blended into every empirical
# estimate. Large enough that a 2-record sample can't produce a wild
# frequency, small enough that a few thousand real records dominate it.
SMOOTHING = 10.0

# Clamp on p_coincide: no single field is allowed to claim more than
# log2(rel / MIN_P) bits, since a record's stated value can be wrong or
# stale and the population estimate is itself approximate.
MIN_P = 0.02
MAX_P = 0.98

# How many missing persons we assume exist when the database is too small
# to tell us — only used for the default prior on "a random pair is the
# same person".
DEFAULT_N_MISSING = 3000
# Fraction of unidentified persons assumed to also be in the missing-
# persons data at all; the rest were never reported (or reported
# elsewhere), so no amount of evidence can match them.
P_UNIDENTIFIED_IS_REPORTED = 0.5

# Hand-written priors, used only to smooth sparse data / as the default
# model. Rough US-wide proportions; values not listed get UNLISTED_P.
UNLISTED_P = 0.03
PRIOR_SEX = {"male": 0.55, "female": 0.45}
PRIOR_RACE = {"white": 0.5, "hispanic": 0.25, "black": 0.12, "asian": 0.05, "other": 0.05}
PRIOR_HAIR = {"brown": 0.4, "black": 0.3, "blond": 0.12, "gray": 0.08, "red": 0.04, "bald": 0.03}
PRIOR_EYE = {"brown": 0.55, "blue": 0.2, "hazel": 0.1, "green": 0.08, "gray": 0.03, "black": 0.03}

# Width (in the field's own units) of the plausible range, for the default
# "uniform over the range" coincidence estimate when no population data.
PRIOR_SPAN = {"age": 60.0, "height": 30.0, "weight": 150.0}
# How far apart two values can be and still count as "agreeing" — absorbs
# measurement/estimation noise on both sides.
TOLERANCE = {"age": 2.0, "height": 2.0, "weight": 15.0}
# For the date field: remains found no more than this long before the
# missing date are still treated as consistent (see scoring.py).
DATE_SLACK_DAYS = 30
PRIOR_DATE_SPAN_DAYS = 20 * 365.0

_RACE_SYNONYMS = {
    "caucasian": "white",
    "european descent": "white",
    "european": "white",
    "white or caucasian": "white",
    "black or african american": "black",
    "african american": "black",
    "hispanic or latino": "hispanic",
    "latino": "hispanic",
    "latina": "hispanic",
}
_ASIAN = {
    "chinese", "filipino", "japanese", "korean", "vietnamese", "indian", "asian indian",
    "other asian", "cambodian", "laotian", "thai", "hmong", "pacific islander", "samoan",
    "hawaiian", "guamanian",
}
_STOP_TOKENS = {"unknown", "possibly", "or", "and", "light", "dark", "med", "medium", "none"}
_TOKEN_RE = re.compile(r"[a-z]+")


def normalize_race(value: str | None) -> str | None:
    if not value:
        return None
    v = " ".join(value.lower().split())
    if v in ("unknown", ""):
        return None
    v = _RACE_SYNONYMS.get(v, v)
    return "asian" if v in _ASIAN else v


def color_tokens(value: str | None) -> frozenset[str]:
    """Words of a free-text hair/eye colour, minus filler. "BLOND OR
    STRAWBERRY" -> {blond, strawberry}; "Brown/Gray" -> {brown, gray}."""
    if not value:
        return frozenset()
    words = {w for w in _TOKEN_RE.findall(value.lower()) if w not in _STOP_TOKENS}
    return frozenset("blond" if w == "blonde" else w for w in words)


def feature_tokens(features: list[str]) -> frozenset[str]:
    return frozenset(w for w in _TOKEN_RE.findall(" ".join(features).lower()) if len(w) > 2)


def _clamp(p: float) -> float:
    return min(MAX_P, max(MIN_P, p))


def bits(p_agree_if_same: float, p_coincide: float) -> float:
    """Weight of evidence for agreement, in bits."""
    return math.log2(p_agree_if_same / _clamp(p_coincide))


def disagree_bits(p_agree_if_same: float, p_coincide: float) -> float:
    """Weight of evidence for disagreement (usually negative), in bits."""
    return math.log2((1.0 - p_agree_if_same) / (1.0 - _clamp(p_coincide)))


class PopulationModel:
    def __init__(self, records: list[PersonRecord] | None = None):
        records = records or []
        missing = [r for r in records if r.record_type == RecordType.MISSING]
        unidentified = [r for r in records if r.record_type == RecordType.UNIDENTIFIED]
        self.n_missing = len(missing)
        self.n_unidentified = len(unidentified)
        pooled = missing + unidentified

        self._sex = Counter(r.physical.sex.value for r in pooled if r.physical.sex.value != "unknown")
        self._race = Counter(v for v in (normalize_race(r.physical.race_ethnicity) for r in pooled) if v)
        self._hair = self._token_counts(r.physical.hair_color for r in pooled)
        self._eye = self._token_counts(r.physical.eye_color for r in pooled)
        self._n_hair = sum(1 for r in pooled if color_tokens(r.physical.hair_color))
        self._n_eye = sum(1 for r in pooled if color_tokens(r.physical.eye_color))
        self._features = Counter()
        n_features = 0
        for r in pooled:
            toks = feature_tokens(r.physical.distinctive_features)
            if toks:
                n_features += 1
                self._features.update(toks)
        self._n_features = n_features

        # Per-side sorted interval endpoints for overlap counting.
        self._intervals = {
            "age": self._interval_pools(missing, unidentified, "age_min", "age_max"),
            "height": self._interval_pools(missing, unidentified, "height_in_min", "height_in_max"),
            "weight": self._interval_pools(missing, unidentified, "weight_lb_min", "weight_lb_max"),
        }
        self._m_dates = sorted(r.event.event_date.toordinal() for r in missing if r.event.event_date)
        self._u_dates = sorted(r.event.event_date.toordinal() for r in unidentified if r.event.event_date)

    # ---- prior on "this pair is the same person" ------------------------

    @property
    def prior_bits(self) -> float:
        """log2 prior odds that a random missing/unidentified pair is the
        same person: each reported unidentified person matches at most
        one of the n_missing records, so ~ P(reported) / n_missing."""
        n = self.n_missing or DEFAULT_N_MISSING
        p = P_UNIDENTIFIED_IS_REPORTED / n
        return math.log2(p / (1.0 - p))

    # ---- categorical ----------------------------------------------------

    @staticmethod
    def _smoothed(count: int, n: int, prior: float) -> float:
        return (count + SMOOTHING * prior) / (n + SMOOTHING)

    def sex_p(self, sex: str) -> float:
        return self._smoothed(self._sex[sex], sum(self._sex.values()), PRIOR_SEX.get(sex, UNLISTED_P))

    def race_p(self, race: str) -> float:
        return self._smoothed(self._race[race], sum(self._race.values()), PRIOR_RACE.get(race, UNLISTED_P))

    def race_p_any(self) -> float:
        """P(two random records share a race value)."""
        keys = set(self._race) | set(PRIOR_RACE)
        return sum(self.race_p(k) ** 2 for k in keys) if keys else 0.0

    @staticmethod
    def _token_counts(values) -> Counter:
        c: Counter = Counter()
        for v in values:
            c.update(color_tokens(v))
        return c

    def color_p(self, kind: str, token: str) -> float:
        counts, n, prior = (
            (self._hair, self._n_hair, PRIOR_HAIR) if kind == "hair" else (self._eye, self._n_eye, PRIOR_EYE)
        )
        return self._smoothed(counts[token], n, prior.get(token, UNLISTED_P))

    def color_p_any(self, kind: str) -> float:
        """P(two random records share at least one colour word)."""
        counts, prior = (self._hair, PRIOR_HAIR) if kind == "hair" else (self._eye, PRIOR_EYE)
        return min(1.0, sum(self.color_p(kind, t) ** 2 for t in set(counts) | set(prior)))

    def feature_p(self, token: str) -> float:
        # Prior: a word in a feature list is unusual unless proven common.
        return self._smoothed(self._features[token], self._n_features, 0.05)

    # ---- continuous (age / height / weight) ------------------------------

    @staticmethod
    def _interval_pools(missing, unidentified, lo_attr, hi_attr):
        def pool(records):
            ivs = [
                (getattr(r.physical, lo_attr), getattr(r.physical, hi_attr))
                for r in records
                if getattr(r.physical, lo_attr) is not None and getattr(r.physical, hi_attr) is not None
            ]
            return sorted(a for a, _ in ivs), sorted(b for _, b in ivs)

        return {"missing": pool(missing), "unidentified": pool(unidentified)}

    @staticmethod
    def _count_overlapping(pool, qlo: float, qhi: float) -> tuple[int, int]:
        starts, ends = pool
        n = len(starts)
        ended_before = bisect_left(ends, qlo)
        starts_after = n - bisect_right(starts, qhi)
        return n - ended_before - starts_after, n

    def interval_p(self, field: str, lo: float, hi: float) -> float:
        """P(a random record on the other side of a pair agrees with an
        interval [lo, hi] on this field), averaged over both directions
        (random unidentified vs this missing range, and random missing vs
        this unidentified range). Wider ranges are easier to hit, so they
        are automatically worth fewer bits than narrow ones."""
        tol = TOLERANCE[field]
        prior = _clamp((hi - lo + 2 * tol) / PRIOR_SPAN[field])
        ps = []
        for side in ("missing", "unidentified"):
            count, n = self._count_overlapping(self._intervals[field][side], lo - tol, hi + tol)
            ps.append(self._smoothed(count, n, prior))
        return sum(ps) / len(ps)

    # ---- date ------------------------------------------------------------

    def date_p(self, m_ordinal: int, u_ordinal: int) -> float:
        """P(a random pair is at least this chronologically close): the
        unidentified record found no earlier than DATE_SLACK before the
        missing date and no later than this pair's gap after it. A tail
        probability — found-soon-after is rare, found-decades-later isn't."""
        delta = u_ordinal - m_ordinal
        reach = max(delta, 0)
        prior = _clamp((reach + DATE_SLACK_DAYS) / PRIOR_DATE_SPAN_DAYS)
        # random unidentified found within [m - slack, m + reach]
        u_count = bisect_right(self._u_dates, m_ordinal + reach) - bisect_left(self._u_dates, m_ordinal - DATE_SLACK_DAYS)
        # random missing with date within [u - reach, u + slack]
        m_count = bisect_right(self._m_dates, u_ordinal + DATE_SLACK_DAYS) - bisect_left(self._m_dates, u_ordinal - reach)
        return (
            self._smoothed(u_count, len(self._u_dates), prior)
            + self._smoothed(m_count, len(self._m_dates), prior)
        ) / 2


DEFAULT_MODEL = PopulationModel()
