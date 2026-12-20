"""#820: per-install database path mapping across platforms and install identities."""
from __future__ import annotations

import install_store
import paths

APP = paths.APP_DIR


def _platform(monkeypatch, value):
    monkeypatch.setattr(paths.sys, "platform", value)


def test_win32_state_lives_in_roaming_appdata(tmp_path, monkeypatch):
    monkeypatch.delenv("APPDATA", raising=False)
    _platform(monkeypatch, "win32")
    assert paths.install_state_dir(tmp_path) == tmp_path / "AppData" / "Roaming" / APP


def test_macos_state_uses_application_support(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    _platform(monkeypatch, "darwin")
    assert paths.install_state_dir(tmp_path) == tmp_path / "Library" / "Application Support" / APP


def test_flatpak_and_linux_honour_xdg_state_home(tmp_path, monkeypatch):
    sandbox = tmp_path / "flatpak-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(sandbox))
    _platform(monkeypatch, "linux")
    assert paths.install_state_dir(tmp_path) == sandbox / APP


def test_macos_honours_an_explicit_xdg_state_home(tmp_path, monkeypatch):
    sandbox = tmp_path / "xdg"
    monkeypatch.setenv("XDG_STATE_HOME", str(sandbox))
    _platform(monkeypatch, "darwin")
    assert paths.install_state_dir(tmp_path) == sandbox / APP


def test_relative_xdg_state_home_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    _platform(monkeypatch, "linux")
    assert paths.install_state_dir(tmp_path) == tmp_path / ".local" / "state" / APP


def test_two_users_get_distinct_state_roots(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    _platform(monkeypatch, "linux")
    assert paths.install_state_dir(tmp_path / "user-one") != paths.install_state_dir(tmp_path / "user-two")


def test_install_identity_reuses_a_generation_and_isolates_roots(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setattr(install_store.paths, "install_state_dir", lambda: state)
    root_a = tmp_path / "A"
    root_b = tmp_path / "B"
    for root in (root_a, root_b):
        (root / "releases" / "abc123").mkdir(parents=True)

    from_generation = install_store.database_path(root_a / "releases" / "abc123")
    from_root = install_store.database_path(root_a)
    other_root = install_store.database_path(root_b)

    assert from_generation == from_root  # a generation belongs to its installation
    assert other_root != from_root  # two install roots have distinct identities
    assert from_root.parent.parent == state / "installs"
    assert from_root.name == install_store.DB_NAME
