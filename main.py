"""
Goel v1 pipeline entry point.

    python main.py

Reads sample data, scores every missing-vs-unidentified pair, and writes a
Markdown review report. This is intentionally the simplest possible
end-to-end run — swap SAMPLE_PATH / add more JsonFileAdapter sources once
real (permitted) data extraction exists.
"""

from __future__ import annotations

from pathlib import Path

from goel.ingest.base import JsonFileAdapter
from goel.match.pipeline import find_candidates
from goel.report import render_markdown

SAMPLE_PATH = Path(__file__).parent / "data" / "sample" / "records.json"
REPORT_PATH = Path(__file__).parent / "reports" / "candidates.md"


def main():
    adapter = JsonFileAdapter(SAMPLE_PATH, source_name="sample")
    records = adapter.load()
    print(f"Loaded {len(records)} records from {SAMPLE_PATH}")

    results = find_candidates(records, min_score=0.5)
    print(f"Found {len(results)} candidate pair(s) above threshold")

    report = render_markdown(results)
    REPORT_PATH.parent.mkdir(exist_ok=True)
    REPORT_PATH.write_text(report)
    print(f"Report written to {REPORT_PATH}")


if __name__ == "__main__":
    main()
