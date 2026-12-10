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

## What's here (v2)

v1 was a skeleton that scored a static sample file once. v2 is the real
pipeline: a persistent database, source adapters that can actually reach a
permitted feed, and a daily scheduled check — while keeping v1's central
guardrail intact: **nothing is scraped from a specific site until a human
has deliberately turned that source on** (see "Turning on a real source"
below).

```
goel/
  schema.py            # normalized PersonRecord model (+ to/from-dict for storage)
  db.py                 # SQLite: upsert/dedup, change detection, candidate persistence
  cli.py                 # `python -m goel.cli {init-db,ingest,match,daily,status,review}`
  ingest/
    base.py              # SourceAdapter interface + JsonFileAdapter + shared mapping logic
    csv_file.py            # CSV variant, for manual exports
    fetch.py                # PoliteFetcher: host allowlist + robots.txt + rate limit + cache
    open_feed.py             # generic adapter for sources with an actual open JSON API
    registry.py               # builds adapters from config/sources.json + manual_exports/
  match/
    scoring.py            # transparent, explainable structured-attribute similarity score
    pipeline.py             # brute-force pairwise candidate search (skips UNCLAIMED — see schema.py)
  report.py               # renders ranked candidates as a Markdown review report
config/sources.json      # declarative source list — everything ships disabled by default
data/sample/records.json  # hand-written sample dataset (one planted true match), used by main.py
data/manual_exports/       # drop a permitted CSV/JSON export here; auto-picked-up, gitignored
.github/workflows/daily-check.yml  # the "runs a quick check every day or so" scheduler
main.py                # unchanged: simplest possible demo, sample data only, no DB
tests/                  # pytest unit + integration tests
```

### Run it

```bash
pip install -r requirements.txt      # stdlib-only beyond pytest — no new deps in v2
python3 -m pytest                    # all tests

python3 main.py                      # v1 demo: sample data -> reports/candidates.md, no DB

python3 -m goel.cli init-db          # create data/goel.db
python3 -m goel.cli ingest           # pull every *enabled* source into the DB (see below)
python3 -m goel.cli match            # re-score all active records, persist candidates
python3 -m goel.cli daily            # ingest + match + write reports — the one command a
                                      # schedule should call; safe to run with zero sources
                                      # enabled (it's then a real, if empty, no-op pipeline)
python3 -m goel.cli status           # counts: active records by type/source, candidates by status
python3 -m goel.cli review namus:MP-0001 namus:UP-9001 --status dismissed
```

### The database

`data/goel.db` (plain SQLite, checked into the repo — see "Publishing" below)
tracks three things:

- **Records**, upserted by `(source, source_case_id)` on every run. A
  content hash means re-ingesting unchanged data is a no-op; a case that
  drops out of a source's feed (resolved, closed, pulled) is marked
  `inactive`, never silently deleted — history stays intact.
- **Candidate matches**, persisted by the `(missing, unidentified)` pair,
  so a daily run can report *only what's new* (`reports/new_candidates.md`)
  instead of the same pairs resurfacing forever, and so a reviewer's
  `dismissed` call actually sticks.
- **Ingestion runs**, one row per source per run (ok/error, counts), for
  `goel status` and for debugging a source that started failing.

### The daily check

`.github/workflows/daily-check.yml` runs `goel.cli daily` on a cron
schedule (and on manual dispatch) and commits `data/goel.db` +
`reports/*.md` when anything changed. That commit *is* "runs a quick check
every day or so to find new info" — a real, timestamped, git-diffable
record, in keeping with this project's stated goal of a public reviewable
artifact. It's a no-op-but-real commit until you enable a source.

### Turning on a real source

This is still the load-bearing rule from v1, now with the actual mechanism
to act on it once you're ready:

1. **Read the source's current terms of use / robots.txt yourself** and
   confirm automated access (or the specific manual export you're using)
   is permitted, including redistribution — Goel will commit derived data
   about real people into this repo's public git history once a source is
   live (see "Publishing"), so that's the bar, not just "can I fetch it."
   This repo does not and cannot certify that for you — the research
   done while building v2 (see `config/sources.json`'s entries)
   was itself done with *no direct access to the target sites*
   (this session's network egress was restricted to search-engine
   results only), so treat those notes as a starting point, not a
   verification.
2. Pick a mechanism:
   - **Actual open feed** (an API meant for machine consumption, e.g. a
     government Socrata/CKAN portal): add an entry to `config/sources.json`
     with `"kind": "open_feed_json"` and a `field_map`.
   - **Manual export** (the only option for a source that gates bulk
     access but lets you search/export through its own UI, or a records
     custodian who sends you a file): drop a `.json`/`.csv` file — shaped
     per `goel/ingest/base.py`'s `NORMALIZED_SHAPE_DOC` — in
     `data/manual_exports/`. No config or code change needed.
   - **NamUs specifically**: its public site is searchable by anyone, and
     bulk/automated access through NamUs/OJP's own formal "trusted
     external client" data-import partnership is still the properly
     sanctioned path (see the `namus` template entry in
     `config/sources.json`). Short of that: `scripts/fetch_namus_ca_unidentified.py`
     fetches California's Unidentified Persons cases from the same
     public, unauthenticated JSON API NamUs's own case pages use
     client-side, and writes a manual export — run it yourself (it's
     deliberately a plain script, not something Goel's own pipeline
     invokes: see its module docstring for why, which comes down to
     `api.ojp.gov/robots.txt` explicitly disallowing AI-agent user
     agents specifically, not generic automation). Re-run it periodically
     to refresh; it isn't wired into the daily workflow.
3. **Verify the field_map against the live response**, not just the URL.
   Every `open_feed_json` template entry in `config/sources.json` includes
   a `Verify: curl ...` command in its `notes` — run it and compare the
   keys it prints against the entry's `field_map` values. Nothing in this
   repo has been fetched from inside this codebase (see caveat above), so
   treat every template's `field_map` as an unverified guess until you've
   checked it against a live response.
4. Add the source's hostname to `goel/ingest/fetch.py`'s `ALLOWED_HOSTS`
   with a one-line note on why it's permitted — `PoliteFetcher` refuses to
   fetch any host not listed there, on purpose. `robots.txt` is still
   checked and rate limiting still applies even once a host is allowlisted.
5. Set `"enabled": true` for that entry in `config/sources.json`.

### Publishing

The daily workflow commits what it finds. For the class of data Goel
handles, that's the point, not a leak: missing-person alerts and
unidentified-remains cases are published by their sources *in order to be
redistributed and seen by more people* — the same logic NamUs, Doe
Network, The Charley Project, and every "have you seen this person" flyer
already run on. That's different from most personal-data questions, and
it's why step 1 above is about the *source's* terms, not a general
privacy gate bolted onto the pipeline. This repository is public
(confirmed via the GitHub API while building this), so treat "enabling a
source" and "publishing what it contains, indefinitely, in git history" as
the same decision — because today, with zero sources enabled, they are:
nothing has been ingested from a live source yet, so nothing real has
been published.

## Deliberate scope decisions

- **Matching is structured-attribute similarity, not ML/embeddings, but
  evidence-weighted.** Each field contributes *bits of evidence*:
  agreement is worth `log2(P(agree | same person) / P(agree | unrelated
  pair))`, with the coincidence rate measured from the records in the
  database (`goel/match/model.py`). Both being male is worth under a bit;
  agreeing on a narrow weight range or a rare hair colour is worth
  several; a disagreement costs bits; a missing field contributes nothing.
  Physically impossible pairs (sex mismatch, big height gap, remains found
  before the disappearance) are hard-rejected. Summed bits plus a prior
  ("a random pair is almost never a match") become a 0-1 score — the
  estimated probability the pair is real, which is what `min_score`
  thresholds. Every field's bits and reasoning are shown to the reviewer.
- **`UNCLAIMED` (identity known, no next-of-kin) is stored but never
  matched.** Matching only makes sense between `MISSING` and
  `UNIDENTIFIED` — an unclaimed person already has a name. See
  `goel/schema.py`'s `RecordType.UNCLAIMED` docstring.
- **No page-scraping (HTML parsing) adapter exists, even as a template.**
  `open_feed.py` only speaks to endpoints meant for machine consumption.
  Parsing a page meant for a browser is far more fragile and far more
  ToS-sensitive — that's a bigger, separate decision than turning on an
  already-open feed, deliberately not templated here.
- **SQLite, checked into git, no ORM.** Small and stable enough that
  hand-written SQL is easier to audit than a mapper, and a tracked file is
  simpler than standing up an external DB for a project this size. Revisit
  if the dataset or contributor count outgrows it.
- **Output is a Markdown report, not a live website or a Reddit bot.**
  Keeps the loop short: generate a report, look at it, hand it to a human
  reviewer.

## Natural next steps (not yet built)

1. A real adapter for whichever source you get permitted access to first
   (see "Turning on a real source") — the mechanism now exists, but no
   specific source has been verified end-to-end against live data from
   inside this codebase.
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
5. A richer review workflow than `goel review` (a GitHub issue per
   candidate, or a small web UI) if the reviewer isn't comfortable on the
   command line.
