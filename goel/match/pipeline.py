"""
Pairwise matching pipeline: given all missing + unidentified records, find
the top candidate pairs for human review.

v1 was brute-force O(n*m) pairwise scoring over every missing/unidentified
pair — fine at a few hundred unidentified records, but adding NamUs's
~3,040 California unidentified-persons cases (2026-12-08) pushed total
pairs from ~380K to ~10M and made full `daily` runs take uncomfortably
long. The one pre-filter applied here (bucket by sex) is safe rather than
approximate: goel/match/scoring.py's score_pair hard-disqualifies a known
sex mismatch (score 0, same as the height-gap check), so skipping those
pairs before scoring is provably identical to scoring and discarding them
— it changes nothing about which pairs can match, just skips calling
score_pair on ones that can't. A missing or unidentified record with
unknown sex still gets compared against everything, since "unknown" isn't
a mismatch.

Further pre-filtering (by decade, by state) isn't done here yet because
neither is a hard disqualify in scoring.py today — doing so would change
results, not just skip provably-dead pairs, so it needs its own decision
about tightening the scoring rules first, not just a pipeline change.
"""

from __future__ import annotations

from collections import defaultdict

from goel.match.model import PopulationModel
from goel.match.scoring import MatchResult, score_pair
from goel.schema import PersonRecord, RecordType, Sex


def find_candidates(
    records: list[PersonRecord],
    min_score: float = 0.6,
    top_n: int = 50,
    model: PopulationModel | None = None,
) -> list[MatchResult]:
    # Field rarities (and the prior) are measured from the records being
    # matched, so what counts as a coincidence tracks the actual data.
    model = model or PopulationModel(records)
    missing = [r for r in records if r.record_type == RecordType.MISSING]
    unidentified = [r for r in records if r.record_type == RecordType.UNIDENTIFIED]

    # Bucket unidentified records by sex so a missing record with known
    # sex only scores against unidentified records that could actually
    # be a match (its own sex, or unknown) — see module docstring for
    # why this is safe rather than approximate.
    by_sex: dict[Sex, list[PersonRecord]] = defaultdict(list)
    for u in unidentified:
        by_sex[u.physical.sex].append(u)

    results: list[MatchResult] = []
    for m in missing:
        if m.physical.sex == Sex.UNKNOWN:
            candidate_buckets = (unidentified,)
        else:
            # Iterate the two relevant buckets directly rather than
            # concatenating them into a new list every time through this
            # loop — building a ~1,500-element list per missing record
            # costs about as much as the pairs it skips, which defeated
            # the point the first time this was written.
            candidate_buckets = (by_sex[m.physical.sex], by_sex[Sex.UNKNOWN])
        for bucket in candidate_buckets:
            for u in bucket:
                result = score_pair(m, u, model)
                if result.total_score >= min_score:
                    results.append(result)

    results.sort(key=lambda r: r.total_score, reverse=True)
    return results[:top_n]
