import json
from unittest.mock import patch

import pytest

from goel.cli import main


def test_add_record_flag_mode_writes_valid_record(tmp_path):
    out = tmp_path / "human_entered.json"
    main(
        [
            "add-record", "--case-id", "TIP-1", "--type", "unidentified", "--no-prompt",
            "--file", str(out),
            "--sex", "male", "--age-min", "25", "--age-max", "35", "--state", "TX",
            "--features", "tattoo eagle, scar eyebrow",
            "--source-url", "https://example.org/news-story",
        ]
    )
    [record] = json.loads(out.read_text())
    assert record["case_id"] == "TIP-1"
    assert record["type"] == "unidentified"
    assert record["sex"] == "male"
    assert record["age_min"] == 25
    assert record["distinctive_features"] == ["tattoo eagle", "scar eyebrow"]
    assert record["source_url"] == "https://example.org/news-story"


def test_add_record_upserts_by_case_id(tmp_path):
    out = tmp_path / "human_entered.json"
    main(["add-record", "--case-id", "TIP-1", "--type", "missing", "--no-prompt", "--file", str(out), "--state", "OH"])
    main(["add-record", "--case-id", "TIP-1", "--type", "missing", "--no-prompt", "--file", str(out), "--state", "TX"])

    records = json.loads(out.read_text())
    assert len(records) == 1
    assert records[0]["state"] == "TX"


def test_add_record_second_case_id_appends(tmp_path):
    out = tmp_path / "human_entered.json"
    main(["add-record", "--case-id", "A", "--type", "missing", "--no-prompt", "--file", str(out)])
    main(["add-record", "--case-id", "B", "--type", "unidentified", "--no-prompt", "--file", str(out)])
    records = json.loads(out.read_text())
    assert {r["case_id"] for r in records} == {"A", "B"}


def test_add_record_invalid_type_rejected_by_argparse(tmp_path):
    out = tmp_path / "human_entered.json"
    with pytest.raises(SystemExit):
        main(["add-record", "--case-id", "X", "--type", "not-a-type", "--no-prompt", "--file", str(out)])
    assert not out.exists()


def test_add_record_invalid_date_rejected_and_not_saved(tmp_path):
    out = tmp_path / "human_entered.json"
    with pytest.raises(SystemExit):
        main(
            [
                "add-record", "--case-id", "X", "--type", "missing", "--no-prompt",
                "--file", str(out), "--event-date", "not-a-date",
            ]
        )
    assert not out.exists()


def test_add_record_interactive_prompts_for_unset_fields(tmp_path):
    out = tmp_path / "human_entered.json"
    answers = iter(
        [
            "Jane Doe",  # name
            "female",  # sex
            "30",  # age min
            "40",  # age max
            "",  # height min - skip
            "",  # height max - skip
            "",  # weight min - skip
            "",  # weight max - skip
            "White",  # race
            "",  # hair
            "",  # eye
            "",  # features
            "2020-01-01",  # event date
            "",  # location
            "OH",  # state
            "",  # county
            "walked away",  # narrative
            "",  # photos
            "",  # source url
        ]
    )
    with patch("builtins.input", side_effect=lambda _: next(answers)):
        main(["add-record", "--case-id", "TIP-2", "--type", "missing", "--file", str(out)])

    [record] = json.loads(out.read_text())
    assert record["name"] == "Jane Doe"
    assert record["sex"] == "female"
    assert record["age_min"] == 30
    assert record["state"] == "OH"
    assert record["narrative"] == "walked away"
    assert "height_in_min" not in record


def test_added_record_is_picked_up_by_daily_run(tmp_path):
    manual_dir = tmp_path / "data" / "manual_exports"
    manual_dir.mkdir(parents=True)
    export_path = manual_dir / "human_entered.json"

    config_path = tmp_path / "sources.json"
    config_path.write_text(json.dumps({"manual_exports_dir": "data/manual_exports", "sources": []}))

    main(
        [
            "add-record", "--case-id", "TIP-1", "--type", "missing", "--no-prompt",
            "--file", str(export_path), "--sex", "male", "--state", "TX",
        ]
    )
    main(
        [
            "--db", str(tmp_path / "goel.db"),
            "--config", str(config_path),
            "--base-dir", str(tmp_path),
            "--reports-dir", str(tmp_path / "reports"),
            "daily",
        ]
    )

    from goel import db

    conn = db.connect(str(tmp_path / "goel.db"))
    summary = db.summarize(conn)
    assert summary["active_records_by_source"] == {"human_entered": 1}
