from goel.ingest.csv_file import CsvFileAdapter
from goel.schema import RecordType


def test_csv_adapter_parses_types_and_lists(tmp_path):
    csv_path = tmp_path / "export.csv"
    csv_path.write_text(
        "case_id,type,name,sex,age_min,age_max,distinctive_features,event_date,event_date_is_estimate,state\n"
        "UP-1,unidentified,,male,25,35,tattoo eagle|scar eyebrow,1995-06-12,true,TX\n"
        "MP-1,missing,Jane Doe,female,20,30,,2000-01-01,false,OH\n"
    )
    records = CsvFileAdapter(csv_path, source_name="manual_test").load()
    assert len(records) == 2

    up = next(r for r in records if r.source_case_id == "UP-1")
    assert up.source == "manual_test"
    assert up.record_type == RecordType.UNIDENTIFIED
    assert up.physical.age_min == 25
    assert up.physical.age_max == 35
    assert up.physical.distinctive_features == ["tattoo eagle", "scar eyebrow"]
    assert up.event.event_date_is_estimate is True
    assert up.name is None

    mp = next(r for r in records if r.source_case_id == "MP-1")
    assert mp.name == "Jane Doe"
    assert mp.physical.distinctive_features == []
    assert mp.event.event_date_is_estimate is False


def test_csv_adapter_handles_missing_optional_columns(tmp_path):
    csv_path = tmp_path / "minimal.csv"
    csv_path.write_text("case_id,type\nUP-1,unidentified\n")
    [record] = CsvFileAdapter(csv_path, source_name="src").load()
    assert record.source_case_id == "UP-1"
    assert record.physical.age_min is None
    assert record.physical.distinctive_features == []
