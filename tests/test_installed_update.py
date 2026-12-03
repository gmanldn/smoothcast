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


# Launcher-injected variables that must never reach the installed updater.
_INJECTED = (
    "SMOOTHCAST_HANDOFF", "SMOOTHCAST_UPDATE_APPLIED",
    "SMOOTHCAST_LATEST_DEVELOP_TIP", "SMOOTHCAST_ACTIVATION_READY",
)


@pytest.mark.parametrize("checkout", ["clean", "dirty", "behind", "ahead", "detached", "deleted"])
def test_refresh_runs_only_the_installed_remote_updater(tmp_path, monkeypatch, checkout):
    installed = _installed(tmp_path)
    source = tmp_path / checkout
    if checkout != "deleted":
        source.mkdir()
        (source / ".git").mkdir()
        (source / ".git" / "HEAD").write_text("ref: refs/heads/develop\n", encoding="utf-8")
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(source))
    monkeypatch.setenv("PYTHONPATH", str(source))
    monkeypatch.setenv("GIT_DIR", str(source / ".git"))
    # The launcher (and any caller) may inject extra state. None of it may reach
    # the installed updater, which resolves its own candidate from the remote.
    for name in _INJECTED:
        monkeypatch.setenv(name, "injected")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(updater.subprocess, "run", run)

    assert updater.refresh(installed, "linux", lambda: []) == 0

    args, kwargs = run.call_args
    assert args[0] == [str(installed / ".venv/bin/python"),
                       str(installed / "setup/auto_update.py"), "--run",
                       "--installed", str(installed)]
    assert kwargs["env"]["PYTHONPATH"] == os.pathsep.join(
        (str(installed / "setup"), str(installed / "src")))
    assert not (set(kwargs["env"]) & set(_INJECTED))
    assert not any(key.startswith("GIT_") for key in kwargs["env"])
    assert kwargs["timeout"] == 1800 and kwargs["check"] is False


def test_checkout_state_cannot_change_the_installed_invocation(tmp_path, monkeypatch):
    """Every invoking-checkout state yields a byte-identical installed call.

    The installed updater selects and qualifies its own candidate from the
    official remote, so a dirty/behind/ahead/detached checkout, or a missing
    one, cannot change the command or environment it runs under.
    """
    installed = _installed(tmp_path)
    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(updater.subprocess, "run", Mock(side_effect=record))
    for state in ("clean", "dirty", "behind", "ahead", "detached", "deleted"):
        source = tmp_path / state
        if state != "deleted":
            (source / ".git").mkdir(parents=True)
        monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(source))
        monkeypatch.setenv("GIT_DIR", str(source / ".git"))
        assert updater.refresh(installed, "linux", lambda: []) == 0

    assert len(calls) == 6
    argv, env = calls[0]
    for later_argv, later_env in calls[1:]:
        assert later_argv == argv
        assert later_env == env


@pytest.mark.parametrize("target,running", [("macos", False), ("windows", False),
                                              ("linux", True)])
def test_refresh_skips_non_linux_or_live_install(tmp_path, monkeypatch, target, running):
    monkeypatch.setattr(updater.subprocess, "run", Mock())
    assert updater.refresh(tmp_path, target, lambda: [1] if running else []) == 0
    updater.subprocess.run.assert_not_called()


def test_unavailable_updater_preserves_the_current_install(tmp_path, capsys):
    assert updater.refresh(tmp_path, "linux", lambda: []) == 0
    err = capsys.readouterr().err
    assert "updater unavailable" in err and "keeping the installed build" in err
    assert "no local checkout is used" in err


@pytest.mark.parametrize("failure", [OSError("offline"), subprocess.TimeoutExpired("updater", 1)])
def test_updater_failure_keeps_existing_runtime_startable(tmp_path, monkeypatch, failure, capsys):
    installed = _installed(tmp_path)
    monkeypatch.setattr(updater.subprocess, "run", Mock(side_effect=failure))
    assert updater.refresh(installed, "linux", lambda: []) == 0
    err = capsys.readouterr().err
    assert "keeping the installed build" in err and "installer" in err


@pytest.mark.parametrize("code", [1, 2, 137])
def test_nonzero_updater_exit_never_falls_back_to_checkout(tmp_path, monkeypatch, code, capsys):
    installed = _installed(tmp_path)
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(checkout))
    run = Mock(return_value=subprocess.CompletedProcess([], code, "", ""))
    monkeypatch.setattr(updater.subprocess, "run", run)

    assert updater.refresh(installed, "linux", lambda: []) == 0

    run.assert_called_once()  # no second, checkout-sourced attempt
    err = capsys.readouterr().err
    assert f"exited {code}" in err and "keeping the installed build" in err
    assert str(checkout) not in err
