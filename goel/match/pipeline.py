"""
Pairwise matching pipeline: given all missing + unidentified records, find
the top candidate pairs for human review.

v1 is brute-force O(n*m) pairwise scoring. That's fine for a few thousand
records (NamUs has tens of thousands total, not millions) and keeps the
code simple; if it ever becomes a bottleneck, add cheap pre-filtering
(bucket by sex + decade + state) before scoring, rather than reaching for
an embedding index on day one.
"""

from __future__ import annotations

from goel.match.scoring import MatchResult, score_pair
from goel.schema import PersonRecord, RecordType


def find_candidates(
    records: list[PersonRecord],
    min_score: float = 0.6,
    top_n: int = 50,
) -> list[MatchResult]:
    missing = [r for r in records if r.record_type == RecordType.MISSING]
    unidentified = [r for r in records if r.record_type == RecordType.UNIDENTIFIED]

    results: list[MatchResult] = []
    for m in missing:
        for u in unidentified:
            result = score_pair(m, u)
            if result.total_score >= min_score:
                results.append(result)

    results.sort(key=lambda r: r.total_score, reverse=True)
    return results[:top_n]
