import sys

import install_store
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


def test_install_state_directory_uses_platform_convention(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    assert paths.install_state_dir(home) == (
        home / "Library" / "Application Support" / paths.APP_DIR)

    state = tmp_path / "xdg-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    assert paths.install_state_dir(home) == state / paths.APP_DIR

    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    assert paths.install_state_dir(home) == home / ".local" / "state" / paths.APP_DIR

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    assert paths.install_state_dir(home) == tmp_path / "roaming" / paths.APP_DIR


def test_install_database_path_comes_from_shared_paths_layer(monkeypatch, tmp_path):
    target = tmp_path / "install-state"
    monkeypatch.setattr(paths, "install_state_dir", lambda: target)
    first_install = tmp_path / "apps" / "smoothcast-a"
    second_install = tmp_path / "apps" / "smoothcast-b"

    first = install_store.database_path(first_install)
    same_install_after_generation_switch = install_store.database_path(
        first_install / "releases" / ("a" * 40))
    second = install_store.database_path(second_install)

    assert first == same_install_after_generation_switch
    assert first != second
    assert first.name == install_store.DB_NAME
    assert first.parent.parent == target / "installs"
    assert target.is_dir()


def test_hls_cache_keeps_existing_root_during_compatibility_window(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "custom-cache"))
    home = tmp_path / "home"

    assert paths.hls_cache_dir(home) == home / ".cache" / paths.APP_DIR

    monkeypatch.setattr(sys, "platform", "win32")
    assert paths.hls_cache_dir(home) == home / ".cache" / paths.APP_DIR
