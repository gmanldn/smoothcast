"""Cold starts delegate to the install-owned qualified remote updater."""
from pathlib import Path
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import installed_update as updater

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/cmdline").is_file(), reason="Linux source refresh"
)


def _installed(tmp_path):
    root = tmp_path / "installed"
    (root / "setup").mkdir(parents=True)
    (root / "src").mkdir()
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    (root / "setup/auto_update.py").touch()
    return root


@pytest.mark.parametrize("checkout", ["clean", "dirty", "detached", "deleted"])
def test_refresh_runs_only_the_installed_remote_updater(tmp_path, monkeypatch, checkout):
    installed = _installed(tmp_path)
    source = tmp_path / checkout
    if checkout != "deleted":
        source.mkdir()
        (source / ".git").mkdir()
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(source))
    monkeypatch.setenv("PYTHONPATH", str(source))
    monkeypatch.setenv("GIT_DIR", str(source / ".git"))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(updater.subprocess, "run", run)

    assert updater.refresh(installed, "linux", lambda: []) == 0

    args, kwargs = run.call_args
    assert args[0] == [str(installed / ".venv/bin/python"),
                       str(installed / "setup/auto_update.py"), "--run",
                       "--installed", str(installed)]
    assert kwargs["env"]["PYTHONPATH"] == os.pathsep.join(
        (str(installed / "setup"), str(installed / "src")))
    assert "SMOOTHCAST_LAUNCH_SOURCE" not in kwargs["env"]
    assert "GIT_DIR" not in kwargs["env"]
    assert kwargs["timeout"] == 1800 and kwargs["check"] is False


@pytest.mark.parametrize("target,running", [("macos", False), ("windows", False),
                                              ("linux", True)])
def test_refresh_skips_non_linux_or_live_install(tmp_path, monkeypatch, target, running):
    monkeypatch.setattr(updater.subprocess, "run", Mock())
    assert updater.refresh(tmp_path, target, lambda: [1] if running else []) == 0
    updater.subprocess.run.assert_not_called()


def test_unavailable_updater_preserves_the_current_install(tmp_path, capsys):
    assert updater.refresh(tmp_path, "linux", lambda: []) == 0
    assert "updater unavailable" in capsys.readouterr().err


@pytest.mark.parametrize("failure", [OSError("offline"), subprocess.TimeoutExpired("updater", 1)])
def test_updater_failure_keeps_existing_runtime_startable(tmp_path, monkeypatch, failure, capsys):
    installed = _installed(tmp_path)
    monkeypatch.setattr(updater.subprocess, "run", Mock(side_effect=failure))
    assert updater.refresh(installed, "linux", lambda: []) == 0
    assert "loading installed build" in capsys.readouterr().err
