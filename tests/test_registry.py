from goel.ingest.registry import build_adapters, load_config


def test_manual_exports_are_discovered_by_filename(tmp_path):
    manual_dir = tmp_path / "data" / "manual_exports"
    manual_dir.mkdir(parents=True)
    (manual_dir / "foo.json").write_text("[]")
    (manual_dir / "bar.csv").write_text("case_id,type\n")
    (manual_dir / "README.md").write_text("ignored")  # not .json/.csv

    config = {"manual_exports_dir": "data/manual_exports", "sources": []}
    result = build_adapters(config, base_dir=tmp_path)

    names = sorted(a.source_name for a in result.adapters)
    assert names == ["bar", "foo"]


def test_disabled_source_is_skipped_with_reason(tmp_path):
    config = {
        "manual_exports_dir": "data/manual_exports",
        "sources": [{"name": "namus", "kind": "open_feed_json", "enabled": False, "notes": "needs agreement"}],
    }
    result = build_adapters(config, base_dir=tmp_path)
    assert result.adapters == []
    assert result.skipped == [("namus", "needs agreement")]


def test_unknown_kind_is_skipped(tmp_path):
    config = {
        "manual_exports_dir": "data/manual_exports",
        "sources": [{"name": "mystery", "kind": "totally_unknown", "enabled": True}],
    }
    result = build_adapters(config, base_dir=tmp_path)
    assert result.adapters == []
    assert "unknown kind" in result.skipped[0][1]


def test_enabled_open_feed_source_is_built(tmp_path):
    config = {
        "manual_exports_dir": "data/manual_exports",
        "sources": [
            {
                "name": "feed", "kind": "open_feed_json", "enabled": True,
                "url": "https://example.com/data.json", "record_type": "unidentified",
                "field_map": {"case_id": "id"},
            }
        ],
    }
    result = build_adapters(config, base_dir=tmp_path)
    assert len(result.adapters) == 1
    assert result.adapters[0].source_name == "feed"


def test_load_config_missing_file_returns_empty_defaults(tmp_path):
    config = load_config(tmp_path / "does_not_exist.json")
    assert config == {"manual_exports_dir": "data/manual_exports", "sources": []}


def test_shipped_config_has_no_source_enabled_by_default():
    # The core safety invariant of this project's "no accidental live
    # scraping" stance, enforced as a test rather than just a comment:
    # config/sources.json as committed must never flip a source on by
    # itself. See README's "Turning on a real source".
    config = load_config()
    assert config["sources"], "expected at least the documented template entries"
    assert all(not s.get("enabled", False) for s in config["sources"])
