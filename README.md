# Goel

An AI-assisted triage tool that cross-references unidentified-person cases
against missing-person cases and surfaces **candidates for human review** —
it does not make identifications.

## Why this exists (and what it doesn't replace)

NamUs already runs automated matching internally, but only within its own
two databases, only on structured fields (dates/geography/demographics),
and results go to the case's assigned law-enforcement contact — not the
public. Goel exists to do the things that gap leaves open:

- Read free-text narratives and distinctive-feature notes, not just
  checkbox fields.
- Cross-reference *across* sources (NamUs, Doe Network, missingkids.org,
  and eventually others) that don't talk to each other.
- Produce a public, reviewable artifact that a volunteer sleuthing
  community (e.g. r/GratefulDoe-style investigators) can pick up and push
  forward, instead of a lead sitting in one detective's queue.

See the design discussion in this repo's issue/PR history for the fuller
reasoning. **Every output of this tool is a lead for a human to verify, never
a claim of identity.**

## What's here (v1)

This is a minimal, working, end-to-end skeleton — not a production scraper
or ML system:

```
goel/
  schema.py          # normalized PersonRecord data model, shared by all sources
  ingest/
    base.py          # SourceAdapter interface + JsonFileAdapter (reads local JSON)
  match/
    scoring.py        # transparent, explainable structured-attribute similarity score
    pipeline.py        # brute-force pairwise candidate search
  report.py           # renders ranked candidates as a Markdown review report
data/sample/records.json   # small hand-written sample dataset (one planted true match)
main.py               # run the whole pipeline end-to-end on the sample data
tests/                 # pytest unit tests for scoring + pipeline
```

Run it:

```bash
pip install -r requirements.txt
python3 main.py            # writes reports/candidates.md
python3 -m pytest tests/   # unit tests
```

## Deliberate scope decisions for v1

- **No live scraping of NamUs / Doe Network / missingkids.org.** Each has
  its own terms of use, and NamUs in particular gates bulk access. Getting
  real data in requires a separate, deliberate decision (an official
  data-sharing request, a permitted export mechanism, rate limiting,
  attribution) — this repo ships a `JsonFileAdapter` that reads data in the
  shape a real adapter should normalize into, so the rest of the pipeline
  can be built and tested now.
- **Matching is structured-attribute similarity, not ML/embeddings.** It's
  a small set of interpretable sub-scores (sex, age-range overlap,
  height-range overlap, race/ethnicity, state, date proximity, shared
  distinctive-feature terms) combined into one score, with every sub-score
  and its reasoning shown to the reviewer. This is intentional: a reviewer
  needs to see *why* a pair was flagged, not just trust a number.
- **Output is a Markdown report, not a live website or a Reddit bot.**
  Keeps the loop short: generate a report, look at it, hand it to a human
  reviewer.

## Natural next steps (not yet built)

1. Real (permitted) ingestion adapters per source, replacing `JsonFileAdapter`.
2. Cheap pre-filtering (bucket by sex/decade/state) before scoring, if the
   dataset grows past a few thousand records and brute-force pairwise
   scoring gets slow.
3. An LLM pass that reads both narratives and writes a short "why a human
   should look at this" rationale, as an additional sub-score alongside the
   structured ones.
4. Face/photo similarity for cases with postmortem photos or forensic
   facial reconstructions, as a separate opt-in sub-score (this is the
   hardest and least reliable component — treat it as supplementary, never
   load-bearing).
5. A review workflow (even just a spreadsheet or GitHub issue per
   candidate) so a human decision is recorded before anything is posted
   publicly or to a subreddit.
