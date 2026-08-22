from pathlib import Path

from goel.ingest.base import JsonFileAdapter
from goel.match.pipeline import find_candidates

SAMPLE_PATH = Path(__file__).parent.parent / "data" / "sample" / "records.json"


def test_pipeline_finds_the_planted_match_and_nothing_else():
    records = JsonFileAdapter(SAMPLE_PATH, source_name="sample").load()
    results = find_candidates(records, min_score=0.5)
    assert len(results) == 1
    assert results[0].missing.source_case_id == "MP-0001"
    assert results[0].unidentified.source_case_id == "UP-9001"
