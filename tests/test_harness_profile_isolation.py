"""The test harness must never resolve application state into the real profile."""
import os
from pathlib import Path

import paths


def test_native_app_paths_remain_inside_disposable_test_home():
    home = Path(os.environ["HOME"]).resolve()
    assert home.name.startswith("smoothcast-test-home-")
    assert Path.home().resolve() == home
    for directory in (paths.config_dir(), paths.cache_dir(), paths.data_dir(),
                      paths.state_dir(), paths.runtime_dir(), paths.hls_cache_dir(),
                      paths.install_state_dir()):
        assert directory.resolve().is_relative_to(home), directory
