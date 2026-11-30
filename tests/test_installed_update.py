"""Offline coverage for cold-start develop updates."""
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
TIP = "b" * 40


@pytest.mark.parametrize("state", ["current", "signed", "unsigned", "offline", "moved"])
def test_only_pinned_signed_tip_reaches_installer(tmp_path, monkeypatch, state, capsys):
    monkeypatch.setattr(updater.checkout_refresh, "installed_revision",
                        lambda _: TIP if state == "current" else "a" * 40)
    apply = Mock(return_value=0)
    monkeypatch.setattr(updater.checkout_refresh, "refresh", apply)

    def git(repo, action, *args, timeout=30):
        assert repo.resolve() != tmp_path.resolve()
        if action == "ls-remote":
            assert args == ("--exit-code", updater.ORIGIN, updater.BRANCH)
            if state == "offline":
                raise subprocess.TimeoutExpired(action, timeout)
            return f"{TIP}\t{updater.BRANCH}"
        if action == "clone":
            assert "--no-checkout" in args
        if action == "rev-parse":
            return "c" * 40 if state == "moved" else TIP
        if action == "verify-commit" and state == "unsigned":
            raise subprocess.CalledProcessError(1, action)
        return ""

    command = Mock(side_effect=git)
    monkeypatch.setattr(updater, "_git", command)
    assert updater.refresh(tmp_path, "linux", lambda: []) == 0
    assert apply.call_count == (state == "signed")
    if state in {"current", "offline"}:
        command.assert_called_once()
    if state in {"unsigned", "moved"}:
        assert all("reset" not in call.args for call in command.call_args_list)
    if state == "unsigned":
        message = capsys.readouterr().err
        assert "installed remote updater" in message
        assert "git pull" not in message


def test_current_remote_tip_is_reported_as_latest(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.checkout_refresh, "installed_revision", lambda _: TIP)
    monkeypatch.setattr(updater, "_git", lambda _repo, *_args, **_kwargs:
                        f"{TIP}\t{updater.BRANCH}")
    monkeypatch.setenv(updater.LATEST_TIP_ENV, "")

    assert updater.refresh(tmp_path, "linux", lambda: []) == 0
    assert os.environ[updater.LATEST_TIP_ENV] == TIP


@pytest.mark.parametrize("signature", ["signed", "unsigned"])
@pytest.mark.parametrize("local_state", ["clean", "dirty", "behind", "detached", "missing"])
def test_installed_update_ignores_developer_checkout(
        tmp_path, monkeypatch, signature, local_state):
    source = tmp_path / local_state
    if local_state != "missing":
        source.mkdir()
        (source / ".git").mkdir()
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(source))
    monkeypatch.setenv(updater.LATEST_TIP_ENV, "")
    registered = Mock(side_effect=AssertionError("developer checkout consulted"))
    monkeypatch.setattr(updater.checkout_refresh, "installed_source", registered)
    monkeypatch.setattr(updater.checkout_refresh, "installed_revision", lambda _: "a" * 40)
    apply = Mock(return_value=0)
    monkeypatch.setattr(updater.checkout_refresh, "refresh", apply)

    def git(repo, action, *args, timeout=30):
        assert repo != source and source not in repo.parents
        if action == "ls-remote":
            assert args == ("--exit-code", updater.ORIGIN, updater.BRANCH)
            return f"{TIP}\t{updater.BRANCH}"
        if action == "rev-parse":
            return TIP
        if action == "verify-commit" and signature == "unsigned":
            raise subprocess.CalledProcessError(1, action)
        return ""

    monkeypatch.setattr(updater, "_git", git)
    installed = tmp_path / "installed"
    assert updater.refresh(installed, "linux", lambda: []) == 0
    assert "SMOOTHCAST_LAUNCH_SOURCE" not in os.environ
    registered.assert_not_called()
    if signature == "unsigned":
        apply.assert_not_called()
    else:
        apply.assert_called_once()
        args, kwargs = apply.call_args
        assert args[0] != source and args[0].name == "source"
        assert args[1] == installed and kwargs == {"verified_tip": TIP}
