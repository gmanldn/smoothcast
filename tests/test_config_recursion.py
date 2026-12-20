"""Hostile deeply nested settings JSON is corrupt data, never a startup crash."""
from __future__ import annotations

import config_control
import config_defaults


def test_deeply_nested_config_is_backed_up_and_defaults_load(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("[" * 200_000, encoding="utf-8")
    cfg = config_control.load_file(path, config_defaults.DEFAULTS)
    assert cfg["quality"] == config_defaults.DEFAULTS["quality"]
    assert (tmp_path / "config.json.corrupt.bak").exists()


def test_save_over_deeply_nested_file_refuses_without_raising(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("[" * 200_000, encoding="utf-8")
    cfg = dict(config_defaults.DEFAULTS)
    assert config_control.save_file(path, cfg) is False
    assert "unreadable" in config_control.last_save_error()
