import sys

import paths


def test_state_and_runtime_use_absolute_xdg_roots(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    state = tmp_path / "state"
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))

    assert paths.state_dir(tmp_path / "home") == state / paths.APP_DIR
    assert paths.runtime_dir(tmp_path / "home") == runtime / paths.APP_DIR


def test_relative_xdg_roots_are_ignored(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "relative/runtime")
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    home = tmp_path / "home"

    assert paths.state_dir(home) == home / ".local" / "state" / paths.APP_DIR
    assert paths.runtime_dir(home) == home / ".cache" / paths.APP_DIR / "runtime"
