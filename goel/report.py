"""
Renders match candidates as a Markdown review report.

Framing matters here: this is a lead-generation tool for human reviewers
(family members, agencies, volunteer sleuths), not an identification tool.
Every candidate is phrased as "worth a human look", never as a match or
identification, and the raw evidence is always shown next to the score so a
reviewer can disagree with the model.
"""

from __future__ import annotations

from datetime import date

from goel.match.scoring import MatchResult


def render_markdown(results: list[MatchResult], generated_on: date | None = None) -> str:
    generated_on = generated_on or date.today()
    lines = [
        "# Goel candidate review report",
        "",
        f"Generated: {generated_on.isoformat()}",
        "",
        "**These are unverified, AI-generated leads for human review only.**",
        "They are not identifications. Do not contact families or make public",
        "claims based on this report. Verified matches must go through NamUs,",
        "the relevant medical examiner/coroner, or law enforcement.",
        "",
        f"{len(results)} candidate pair(s) above threshold.",
        "",
    ]

    for i, result in enumerate(results, start=1):
        m, u = result.missing, result.unidentified
        lines += [
            f"## Candidate {i}: score {result.total_score:.2f} ({result.evidence_bits:+.1f} bits of evidence)",
            "",
            f"- **Missing person**: `{m.key}` — {m.source_url or 'no URL on file'}",
            f"- **Unidentified person**: `{u.key}` — {u.source_url or 'no URL on file'}",
            "",
            "**Why this was flagged:**",
            "",
        ]
        for exp in result.explanations:
            lines.append(f"- {exp.field}: {exp.bits:+.1f} bits — {exp.reason}")
        if m.narrative:
            lines.append(f"\n**Missing person narrative:** {m.narrative}")
        if u.narrative:
            lines.append(f"\n**Unidentified person narrative:** {u.narrative}")
        lines.append("\n---\n")

    return "\n".join(lines)
