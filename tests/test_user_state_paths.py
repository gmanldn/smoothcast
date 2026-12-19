import sys

import pytest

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


def test_two_users_never_share_install_state(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    app = tmp_path / "apps" / "smoothcast"

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "alice" / "state"))
    alice_path = install_store.database_path(app)
    alice = install_store.initialize(alice_path)

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "bob" / "state"))
    bob_path = install_store.database_path(app)
    bob = install_store.initialize(bob_path)

    assert alice_path != bob_path
    assert alice_path.is_file() and bob_path.is_file()
    assert alice["install_id"] != bob["install_id"]

@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_hls_worker_namespaces_partition_the_legacy_root(monkeypatch, tmp_path, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv(paths.MEDIA_WORKER_ENV, raising=False)
    root = paths.hls_cache_dir(tmp_path)
    monkeypatch.setenv(paths.MEDIA_WORKER_ENV, "a" * 32)
    first = paths.hls_cache_dir(tmp_path)
    monkeypatch.setenv(paths.MEDIA_WORKER_ENV, "b" * 32)
    second = paths.hls_cache_dir(tmp_path)
    assert first == root / "media-workers" / ("a" * 32)
    assert second == root / "media-workers" / ("b" * 32)
    assert first != second and first.parent == second.parent
    monkeypatch.delenv(paths.MEDIA_WORKER_ENV)
    assert paths.hls_cache_dir(tmp_path) == root


@pytest.mark.parametrize("value", ["", "..", "../legacy", "/tmp", "A" * 32,
                                   "a" * 31, "a" * 33, "a" * 32 + "\n"])
def test_invalid_media_worker_namespace_never_falls_back_to_shared_root(monkeypatch, tmp_path, value):
    monkeypatch.setenv(paths.MEDIA_WORKER_ENV, value)
    with pytest.raises(ValueError, match="invalid media worker namespace"):
        paths.hls_cache_dir(tmp_path)

def test_hls_engine_and_server_share_only_their_worker_namespace():
    import json
    import os
    from pathlib import Path
    import subprocess

    src = Path(__file__).resolve().parents[1] / "src"
    script = (
        "import json, paths, server, streamer; "
        "print(json.dumps([str(paths.hls_cache_dir()), str(server.ROOT), "
        "str(streamer.ROOT), str(streamer.SESSION_FILE.parent), "
        "str(streamer.PROGRESS_FILE.parent), server.root_fingerprint(server.ROOT)]))"
    )
    observed = []
    for worker in ("a" * 32, "b" * 32):
        env = dict(os.environ, PYTHONPATH=str(src))
        env[paths.MEDIA_WORKER_ENV] = worker
        result = subprocess.run([sys.executable, "-c", script], env=env, cwd=src,
                                check=True, capture_output=True, text=True, timeout=30)
        *roots, fingerprint = json.loads(result.stdout.strip().splitlines()[-1])
        assert len(roots) == 5 and len(set(roots)) == 1
        assert Path(roots[0]).name == worker
        observed.append((roots[0], fingerprint))
    assert observed[0][0] != observed[1][0]
    assert observed[0][1] != observed[1][1]
