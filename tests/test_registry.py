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


def test_every_enabled_source_host_is_allowlisted():
    # Enabling a source in config and allowlisting its host in fetch.py
    # are supposed to be the same decision (README's "Turning on a real
    # source") — this catches the two drifting apart, instead of asserting
    # nothing is ever enabled (which stopped being true once Cook County's
    # Unidentified Persons dataset was verified).
    from urllib.parse import urlparse

    from goel.ingest.fetch import ALLOWED_HOSTS

    config = load_config()
    enabled = [s for s in config["sources"] if s.get("enabled")]
    assert enabled, "expected at least one verified, enabled source"
    for s in enabled:
        host = urlparse(s["url"]).netloc
        assert host in ALLOWED_HOSTS, f"{s['name']} is enabled but {host!r} isn't in fetch.ALLOWED_HOSTS"
