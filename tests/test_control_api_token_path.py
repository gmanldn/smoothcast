import sys
from pathlib import Path

import control_api


def test_token_path_follows_platform_config_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    got = control_api.default_token_path()
    assert got == Path(str(tmp_path / "Roaming")) / "smoothcast" / "control_api_token" or got.parent.parent == tmp_path / "Roaming"
    assert "xdg" not in got.parts


def test_token_path_posix_honours_xdg(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert control_api.default_token_path().parent.parent == tmp_path
