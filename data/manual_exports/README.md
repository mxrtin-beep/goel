# Manual exports

Drop a `.json` (shape documented in `goel/ingest/base.py`'s
`NORMALIZED_SHAPE_DOC`) or `.csv` (same columns) file in this directory and
the next `python -m goel.cli ingest` / `daily` run picks it up automatically
— source name is the filename stem, no config or code changes needed.

This is the place for data you obtained through a *permitted* manual path:
a saved-search export from a site's own UI, a file a records custodian
(medical examiner, coroner, PD) agreed to send you directly, a public
government open-data CSV download. It is not a place to paste in scraped
HTML — if a source only offers that, see `goel/ingest/fetch.py` and the
README's "Turning on a real source" section for what has to happen first.

Files here are gitignored by default (`*.json` and `*.csv` in this
directory) since real case data usually shouldn't be committed to a public
repo without first checking the source's redistribution terms — only the
*database* (`data/goel.db`, built from whatever you ingest) gets committed
by the daily workflow. If you're intentionally shipping a redistributable
sample/fixture, use `data/sample/` instead, or override the ignore rule for
that one file with `git add -f`.
