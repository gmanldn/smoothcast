"""The test harness must never resolve application state into the real profile."""
import os
from pathlib import Path

import conftest
import ipc_platform
import paths


def test_native_app_paths_remain_inside_disposable_test_home():
    home = Path(os.environ["HOME"]).resolve()
    assert home.name.startswith("smoothcast-test-home-")
    assert Path.home().resolve() == home
    for directory in (paths.config_dir(), paths.cache_dir(), paths.data_dir(),
                      paths.state_dir(), paths.hls_cache_dir(), paths.install_state_dir()):
        assert directory.resolve().is_relative_to(home), directory


def test_runtime_dir_and_daemon_endpoint_are_session_private_not_the_real_ones():
    # Runtime files (the daemon socket, token and core lock) live in a short per-session
    # dir, not under HOME: an xdist worker's nested HOME is too long for an AF_UNIX path,
    # which used to fall back to the real /tmp/smoothcast-<uid> (#3588, #3593).
    if os.name == "nt":
        assert paths.runtime_dir().resolve().is_relative_to(Path(os.environ["HOME"]).resolve())
        return
    private = Path(os.environ["XDG_RUNTIME_DIR"]).resolve()
    assert private.name.startswith("sct-") and private != Path(conftest._REAL_XDG_RUNTIME_DIR or "/nonexistent")
    assert paths.runtime_dir().resolve().is_relative_to(private)
    endpoint = ipc_platform.default_endpoint_path().resolve()
    assert endpoint.is_relative_to(private), endpoint
    for real in conftest._REAL_RUNTIME_ROOTS:
        assert not endpoint.is_relative_to(Path(real)), endpoint
