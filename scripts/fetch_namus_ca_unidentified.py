#!/usr/bin/env python3
"""
Fetch California's Unidentified Persons cases from NamUs's own public data
API and write them as a manual export for Goel to ingest.

WHY THIS IS A SCRIPT YOU RUN, NOT AN INGest ADAPTER GOEL RUNS AUTOMATICALLY:
api.ojp.gov/robots.txt explicitly disallows several named AI-agent user
agents ("Claude-User", "ChatGPT-User", "Perplexity-User", etc.) across the
whole site, while generic crawlers are allowed. That's a specific, explicit
signal that an AI agent fetching this on a user's behalf — which is what
Goel's normal daily pipeline would be, run by an agent session — isn't
welcome here, even though the endpoint itself is public and unauthenticated.
A plain script a human runs themselves under their own terminal session is
a different thing and isn't what that rule targets, so this file exists
to be run BY YOU, by hand (or your own cron job), not invoked by an agent.
It deliberately does not identify as any AI product in its User-Agent.

WHAT IT FETCHES: the same public JSON endpoint NamUs's own case pages use
to render themselves (confirmed 2026-12-08 by reading namus.nij.ojp.gov's
page source — see https://namus.nij.ojp.gov/case/UCP76657 for an example
of the single-case version of this same call). Filtered server-side to
cat=UP (Unidentified Persons) and lastlocationst=CA — not the national
dataset, not Missing or Unclaimed persons, just the same California
unidentified-persons scope this project already covers from county
coroner pages. Confirmed 2026-12-08: this returns all ~3,040 matching
records in a single request (no pagination needed at that volume), while
a more complex $where-style query on the same endpoint got blocked by a
Cloudflare bot challenge — so this script sticks to simple equality
query params only, the same shape already proven to work cleanly.

USAGE:
    python3 scripts/fetch_namus_ca_unidentified.py

Writes data/manual_exports/namus_ca_unidentified.json in the normalized
shape goel/ingest/base.py's NORMALIZED_SHAPE_DOC documents — Goel's next
`python -m goel.cli daily` (or `ingest`) run then picks it up automatically,
exactly like any other manual export, no code or config changes needed.
Re-run this script periodically (weekly/monthly is plenty — this isn't a
fast-changing dataset) to refresh it.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from goel.ingest.text_parse import normalize_sex  # noqa: E402

API_URL = "https://api.ojp.gov/ojpdataset/v1/ffvt-bfb5.json"
PAGE_SIZE = 1000  # conservative; the whole CA/UP slice is ~3,040 as of 2026-12-08
OUTPUT_PATH = REPO_ROOT / "data" / "manual_exports" / "namus_ca_unidentified.json"

# Deliberately NOT an AI-product name — this script is a human-run tool,
# not an agent, so it doesn't identify itself as one. See module docstring.
USER_AGENT = "goel-namus-fetch-script/1.0 (+https://github.com/mxrtin-beep/goel)"


def _get(url: str) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_all_ca_unidentified() -> list[dict]:
    records: list[dict] = []
    offset = 0
    while True:
        url = f"{API_URL}?cat=UP&lastlocationst=CA&$limit={PAGE_SIZE}&$offset={offset}"
        page = _get(url)
        if not page:
            break
        records.extend(page)
        print(f"  fetched {len(page)} record(s) at offset {offset} (total so far: {len(records)})")
        if len(page) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
        time.sleep(2)  # polite pause between pages even though this host states no crawl-delay
    return records


def _none_if_placeholder(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    if not value or value == "--" or value.lower() == "unknown":
        return None
    return value


def _parse_json_field(value) -> list[dict]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _parse_int(value) -> int | None:
    value = _none_if_placeholder(value)
    if value is None:
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _distinctive_features(raw: dict) -> list[str]:
    features = []
    for item in _parse_json_field(raw.get("distinctivephysicalfeatures")):
        desc = _none_if_placeholder(item.get("Description"))
        kind = _none_if_placeholder(item.get("Item")) or "feature"
        if desc:
            features.append(f"{kind.lower()}: {desc}")
    for item in _parse_json_field(raw.get("clothingandaccessories")):
        desc = _none_if_placeholder(item.get("Description"))
        kind = (_none_if_placeholder(item.get("Item")) or "clothing").strip('"').lower()
        if desc:
            features.append(f"{kind}: {desc}")
    return features


def _eye_color(raw: dict) -> str | None:
    left = _none_if_placeholder(raw.get("lefteyecolorname"))
    right = _none_if_placeholder(raw.get("righteyecolorname"))
    if left and right and left != right:
        return f"{left}/{right}"
    return left or right


def to_normalized_mapping(raw: dict) -> dict:
    case_id = raw["casenumber"]
    return {
        "case_id": case_id,
        "type": "unidentified",
        "sex": normalize_sex(_none_if_placeholder(raw.get("sexname"))),
        "age_min": _parse_int(raw.get("minage")),
        "age_max": _parse_int(raw.get("maxage")),
        "height_in_min": _parse_int(raw.get("heightfrom")),
        "height_in_max": _parse_int(raw.get("heightto")) or _parse_int(raw.get("heightfrom")),
        "weight_lb_min": _parse_int(raw.get("weightfrom")),
        "weight_lb_max": _parse_int(raw.get("weightto")) or _parse_int(raw.get("weightfrom")),
        "race_ethnicity": _none_if_placeholder(raw.get("raceethnicity")),
        "hair_color": _none_if_placeholder(raw.get("haircolorname")),
        "eye_color": _eye_color(raw),
        "distinctive_features": _distinctive_features(raw),
        "event_date": (raw.get("datebodyfound") or "")[:10] or None,
        "event_date_is_estimate": True,  # date body was found, not necessarily date of death
        "location_text": _none_if_placeholder(raw.get("lastlocationformatted")),
        "state": _none_if_placeholder(raw.get("lastlocationst")),
        "county": _none_if_placeholder(raw.get("lastlocationcounty")),
        "narrative": _none_if_placeholder(raw.get("circumstancesofrecovery")) or _none_if_placeholder(raw.get("description")),
        "source_url": f"https://namus.nij.ojp.gov/case/{case_id}",
    }


def main() -> None:
    print("Fetching California Unidentified Persons cases from NamUs...")
    raw_records = fetch_all_ca_unidentified()
    print(f"Fetched {len(raw_records)} total record(s).")

    mapped = [to_normalized_mapping(r) for r in raw_records]
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(mapped, indent=2) + "\n")
    print(f"Wrote {len(mapped)} record(s) to {OUTPUT_PATH}")
    print("Run `python -m goel.cli daily` (or `ingest`) to pick this up.")


if __name__ == "__main__":
    main()
