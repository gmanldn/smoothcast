"""Deeply nested JSON in a user/state file is treated as corrupt, never a RecursionError."""
from __future__ import annotations

import pytest

DEEP = "[" * 200_000


def _write(path, text=DEEP):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_error_tail_rate_limit_state_means_not_limited(tmp_path):
    import error_tail
    assert error_tail.rate_limit_reason(_write(tmp_path / "s.json"), now=1.0, interval=60) is None


def test_exporters_corrupt_settings_is_a_clean_export_error(tmp_path):
    import exporters
    with pytest.raises(exporters.ExportError):
        exporters._load_config(_write(tmp_path / "config.json"))


def test_ffmpeg_version_cache_nested_file_is_ignored(tmp_path, monkeypatch):
    import ffmpeg_compat
    store = _write(tmp_path / "ffmpeg.json")
    monkeypatch.setattr(ffmpeg_compat, "_store_path", lambda: store)
    assert ffmpeg_compat._persisted(("a",)) is None
    ffmpeg_compat._persist(("a",), (6, 1))  # rewrites over the corrupt file
    assert ffmpeg_compat._persisted(("a",)) == (6, 1)


def test_link_sandbox_nested_qualification_cache_is_unverified(tmp_path, monkeypatch):
    import link_sandbox_probe as lsp
    monkeypatch.setattr(lsp, "_identity", lambda launcher: {"id": 1})
    monkeypatch.setattr(lsp, "cache_path", lambda: _write(tmp_path / "q.json"))
    assert lsp.is_verified("/usr/bin/true") is False


def test_hls_migration_nested_marker_is_already_migrated_without_marker(tmp_path):
    import hls_cache_migration as hcm
    source, target = tmp_path / "src", tmp_path / "dst"
    source.mkdir()
    _write(target / hcm.MARKER)
    assert hcm.migrate(source, target) == {"status": "already-migrated", "marker": None}


def test_headless_fixture_source_nested_file_finds_nothing(tmp_path):
    import headless_discovery
    source = headless_discovery.fixture_scan_source(str(_write(tmp_path / "f.json")))
    assert source() == ([], [])


def test_session_encoder_alive_false_for_nested_session_file(tmp_path):
    import server
    _write(tmp_path / "session.json")
    assert server._session_encoder_alive(tmp_path) is False
