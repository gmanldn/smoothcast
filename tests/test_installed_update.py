"""Cold starts delegate to the install-owned qualified remote updater."""
from pathlib import Path
import os
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import installed_update as updater

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/cmdline").is_file(), reason="Linux source refresh"
)


class _Proc:
    """Stand-in for the spawned updater: exits with ``code`` or outlives any wait."""

    def __init__(self, code=0, hang=False):
        self.code, self.hang, self.waited, self.killed = code, hang, None, False

    def wait(self, timeout=None):
        self.waited = timeout
        if self.hang:
            raise subprocess.TimeoutExpired("updater", timeout)
        return self.code

    def kill(self):
        self.killed = True

    terminate = kill


@pytest.fixture(autouse=True)
def _private_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv(updater.BUDGET_ENV, raising=False)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _spawned(monkeypatch, proc=None):
    calls = []

    def spawn(argv, env, *, installed):
        assert str(installed) == argv[-1]
        calls.append((argv, env))
        if isinstance(proc, BaseException):
            raise proc
        return proc or _Proc()

    monkeypatch.setattr(updater, "_spawn", spawn)
    return calls


def _status(tmp_path):
    import json
    return json.loads((tmp_path / "cache" / "cast-control" / updater.STATUS_NAME).read_text())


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
    proc = _Proc()
    calls = _spawned(monkeypatch, proc)

    assert updater.refresh(installed, "linux", lambda: []) == 0

    (argv, env), = calls
    assert argv == [str(installed / ".venv/bin/python"),
                    str(installed / "setup/auto_update.py"), "--run",
                    "--installed", str(installed)]
    assert env["PYTHONPATH"] == os.pathsep.join(
        (str(installed / "setup"), str(installed / "src")))
    assert not (set(env) & set(_INJECTED))
    assert not any(key.startswith("GIT_") for key in env)
    assert proc.waited == updater.DEFAULT_BUDGET_S == 20.0


def test_checkout_state_cannot_change_the_installed_invocation(tmp_path, monkeypatch):
    """Every invoking-checkout state yields a byte-identical installed call.

    The installed updater selects and qualifies its own candidate from the
    official remote, so a dirty/behind/ahead/detached checkout, or a missing
    one, cannot change the command or environment it runs under.
    """
    installed = _installed(tmp_path)
    calls = _spawned(monkeypatch)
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
    calls = _spawned(monkeypatch)
    assert updater.refresh(tmp_path, target, lambda: [1] if running else []) == 0
    assert calls == []


def test_unavailable_updater_preserves_the_current_install(tmp_path, capsys):
    assert updater.refresh(tmp_path, "linux", lambda: []) == 0
    err = capsys.readouterr().err
    assert "updater unavailable" in err and "keeping the installed build" in err
    assert "no local checkout is used" in err


@pytest.mark.parametrize("failure", [OSError("offline"), subprocess.SubprocessError("x")])
def test_updater_failure_keeps_existing_runtime_startable(tmp_path, monkeypatch, failure, capsys):
    installed = _installed(tmp_path)
    _spawned(monkeypatch, failure)
    assert updater.refresh(installed, "linux", lambda: []) == 0
    err = capsys.readouterr().err
    assert "keeping the installed build" in err and "installer" in err
    assert _status(tmp_path)["state"] == "kept"


def test_budget_expiry_launches_installed_and_leaves_updater_running(tmp_path, monkeypatch, capsys):
    installed = _installed(tmp_path)
    proc = _Proc(hang=True)
    _spawned(monkeypatch, proc)
    monkeypatch.setenv(updater.BUDGET_ENV, "3")
    assert updater.refresh(installed, "linux", lambda: []) == 0
    assert proc.waited == 3.0 and not proc.killed   # transactional updater is never killed
    assert "still running after 3 s" in capsys.readouterr().err
    assert "still running" in _status(tmp_path)["reason"]


@pytest.mark.parametrize("raw,expected", [
    (None, 20.0), ("", 20.0), ("abc", 20.0), ("nan", 20.0), ("0", 20.0), ("-5", 20.0),
    ("601", 20.0), ("inf", 20.0), ("1", 1.0), ("45.5", 45.5), ("600", 600.0)])
def test_budget_override_is_clamped(raw, expected):
    env = {} if raw is None else {updater.BUDGET_ENV: raw}
    assert updater.budget_seconds(env) == expected


def test_success_records_ok_status(tmp_path, monkeypatch):
    _spawned(monkeypatch)
    assert updater.refresh(_installed(tmp_path), "linux", lambda: []) == 0
    assert _status(tmp_path)["state"] == "ok"


def test_status_record_is_bounded_and_unwritable_cache_never_blocks(tmp_path, monkeypatch):
    updater.record_status("kept", "x\n" * 5000)
    assert len(_status(tmp_path)["reason"]) <= updater.MAX_REASON_CHARS
    blocker = tmp_path / "blocked"
    blocker.write_text("file, not a directory")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocker))
    updater.record_status("kept", "reason")   # must swallow the OSError


def test_refresh_never_modifies_a_real_dirty_checkout(tmp_path, monkeypatch):
    """A dirty, wrong-branch git checkout is byte-for-byte unchanged by a boot check."""
    installed = _installed(tmp_path)
    checkout = tmp_path / "checkout"
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    def git(*args):
        subprocess.run(["git", "-C", str(checkout), *args], check=True, env=env,
                       capture_output=True)
    checkout.mkdir()
    git("init", "-q", "-b", "feature/wip")
    (checkout / "a.txt").write_text("one\n")
    git("add", "a.txt")
    git("commit", "-qm", "init")
    (checkout / "a.txt").write_text("dirty edit\n")
    (checkout / "untracked.txt").write_text("new\n")

    def snapshot():
        # Every byte and mtime, .git included; read-only inspection (no git status,
        # which may refresh the index) so the snapshot itself cannot mask a change.
        return {str(p.relative_to(checkout)): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in sorted(checkout.rglob("*")) if p.is_file()}

    before = snapshot()
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(checkout))
    monkeypatch.chdir(checkout)
    _spawned(monkeypatch)
    assert updater.refresh(installed, "linux", lambda: []) == 0
    assert snapshot() == before


@pytest.mark.parametrize("code", [1, 2, 137])
def test_nonzero_updater_exit_never_falls_back_to_checkout(tmp_path, monkeypatch, code, capsys):
    installed = _installed(tmp_path)
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    monkeypatch.setenv("SMOOTHCAST_LAUNCH_SOURCE", str(checkout))
    calls = _spawned(monkeypatch, _Proc(code))

    assert updater.refresh(installed, "linux", lambda: []) == 0

    assert len(calls) == 1  # no second, checkout-sourced attempt
    err = capsys.readouterr().err
    assert f"exited {code}" in err and "keeping the installed build" in err
    assert str(checkout) not in err


def test_real_spawn_uses_installation_not_checkout_cwd(tmp_path, monkeypatch):
    installed = _installed(tmp_path)
    checkout = tmp_path / "dirty checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    argv = ["python", str(installed / "setup/auto_update.py")]
    updater._spawn(argv, {}, installed=installed)
    command, options = calls[0]
    assert command == argv
    assert options["cwd"] == str(installed)
    assert options["start_new_session"] is True
    assert Path.cwd() == checkout
