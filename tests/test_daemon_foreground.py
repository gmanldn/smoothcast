"""Foreground supervision of the boot daemon for an OS service manager (#3720, #2007, #3249)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import daemon_default  # noqa: E402
import daemon_launch  # noqa: E402
import daemon_service as dl  # noqa: E402
import daemon_spawn  # noqa: E402


class FakeProcess:
    """A Popen stand-in that exits when told to (or never)."""

    def __init__(self, code: int | None = 0, *, pid: int = 4242, on_stop: int | None = None):
        self.pid, self.code, self.on_stop = pid, code, on_stop
        self.stopped = self.killed = 0
        self.waits = 0

    def wait(self, timeout=None):
        self.waits += 1
        if self.code is None:
            raise subprocess.TimeoutExpired("daemon", timeout)
        return self.code

    def poll(self):
        return self.code

    def stop(self):
        self.stopped += 1
        if self.on_stop is not None:
            self.code = self.on_stop

    def kill(self):
        self.killed += 1
        self.code = -signal.SIGTERM


def _supervise(process, requested, **kw):
    return dl.supervise(process, requested, stop=lambda p: p.stop(), **kw)


def test_unrequested_clean_exit_restarts_under_service():
    # The updater SIGTERMs the daemon pid, not the wrapper: that must restart on-failure.
    assert _supervise(FakeProcess(0), threading.Event()) == dl.RESTART_STATUS


@pytest.mark.parametrize("code,expected", [(3, 3), (1, 1), (-9, 1)])
def test_child_failure_codes_pass_through(code, expected):
    assert _supervise(FakeProcess(code), threading.Event()) == expected


def test_requested_stop_is_forwarded_once_and_exits_zero():
    child = FakeProcess(None, on_stop=0)
    requested = threading.Event()
    requested.set()
    assert _supervise(child, requested) == 0
    assert child.stopped == 1 and child.killed == 0


def test_stop_escalates_to_kill_after_grace():
    child = FakeProcess(None)  # ignores the stop
    requested = threading.Event()
    requested.set()
    ticks = iter(range(0, 1000, 10))
    assert _supervise(child, requested, grace=30, clock=lambda: next(ticks)) == 1
    assert child.stopped == 1 and child.killed == 1


def test_stop_process_uses_sigterm_on_posix(monkeypatch):
    monkeypatch.setattr(dl, "is_windows", lambda: False)
    sent = []
    child = type("P", (), {"pid": 7, "send_signal": lambda self, s: sent.append(s)})()
    dl.stop_process(child)
    assert sent == [signal.SIGTERM]


def test_stop_process_on_windows_writes_request_not_terminate(monkeypatch, tmp_path):
    monkeypatch.setattr(dl, "is_windows", lambda: True)
    target = tmp_path / "runtime" / "core.stop"
    monkeypatch.setattr(dl, "stop_request_path", lambda: target)
    child = type("P", (), {"pid": 77, "terminate": lambda self: pytest.fail("hard kill")})()
    dl.stop_process(child)
    assert dl.consume_stop_request(target, pid=77) is True
    assert not target.exists()


def test_stop_request_is_private_one_use_and_pid_bound(tmp_path):
    target = tmp_path / "run" / "core.stop"
    dl.request_stop(os.getpid(), path=target)
    if os.name != "nt":
        assert target.stat().st_mode & 0o077 == 0
    assert dl.consume_stop_request(target, pid=os.getpid() + 1) is False  # not ours: left alone
    assert target.exists()
    assert dl.consume_stop_request(target) is True
    assert dl.consume_stop_request(target) is False
    target.write_bytes(b"garbage")
    assert dl.consume_stop_request(target) is False


def test_spawn_attached_keeps_child_in_service_group_with_inherited_output(monkeypatch, tmp_path):
    monkeypatch.setattr(daemon_launch.paths, "ensure_private", lambda p: None)
    monkeypatch.setattr(daemon_launch, "log_path", lambda: tmp_path / "core.log")
    seen = {}

    def popen(command, **kw):
        seen.update(kw)
        return FakeProcess(None)
    monkeypatch.setattr(daemon_launch.subprocess, "Popen", popen)
    monkeypatch.setattr(daemon_spawn, "is_windows", lambda: False)
    daemon_launch.spawn(["x"], cwd=tmp_path, env={})
    assert seen["start_new_session"] is True and "stdout" in seen  # detached default unchanged
    seen.clear()
    holder: list = []
    monkeypatch.setattr(daemon_spawn, "_attached", holder)
    process, _ = daemon_launch.spawn(["x"], cwd=tmp_path, env={})
    assert holder == [process]
    assert "start_new_session" not in seen and "stdout" not in seen and "stderr" not in seen
    monkeypatch.setattr(daemon_spawn, "is_windows", lambda: True)
    monkeypatch.setattr(daemon_launch.subprocess, "DETACHED_PROCESS", 8, raising=False)
    monkeypatch.setattr(daemon_launch.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    seen.clear()
    daemon_launch.spawn(["x"], cwd=tmp_path, env={})
    assert seen["creationflags"] == 512  # attached: no DETACHED_PROCESS, so Ctrl+Break works
    monkeypatch.setattr(daemon_spawn, "_attached", None)
    daemon_launch.spawn(["x"], cwd=tmp_path, env={})
    assert seen["creationflags"] == 8 | 512


def _fake_start(child, *, result=0, record=None):
    """A strict-signature stand-in for launch.start_managed_daemon (no extra kwargs)."""
    def start(command, *, cwd, env, opener, quiet):
        if record is not None:
            record.update(command=command, env=env, quiet=quiet)
        daemon_spawn._attached.append(child)  # what spawn does while foreground
        return result
    return start


def test_run_foreground_supervises_the_spawned_child_and_restores_handlers():
    child = FakeProcess(0)
    restored = []
    code = dl.run_foreground(_fake_start(child), ["d"], cwd=Path("."), env={}, opener=None,
                             quiet=True, install=lambda cb: lambda: restored.append(True))
    assert code == dl.RESTART_STATUS and restored == [True] and daemon_spawn._attached is None


def test_run_foreground_forwards_a_signal_arriving_during_startup():
    child = FakeProcess(None, on_stop=0)
    callbacks = []

    def install(cb):
        callbacks.append(cb)
        return lambda: None

    def start(command, **kw):
        daemon_spawn._attached.append(child)
        callbacks[0]()  # SIGTERM while waiting for the endpoint
        return 0
    assert dl.run_foreground(start, ["d"], cwd=Path("."), env={}, opener=None, quiet=True,
                             install=install, stop=lambda p: p.stop()) == 0
    assert child.stopped == 1


def test_run_foreground_propagates_start_failure_and_missing_child():
    assert dl.run_foreground(lambda *a, **k: 5, ["d"], cwd=Path("."), env={}, opener=None,
                             quiet=True, install=lambda cb: lambda: None) == 5
    assert dl.run_foreground(lambda *a, **k: 0, ["d"], cwd=Path("."), env={}, opener=None,
                             quiet=True, install=lambda cb: lambda: None) == 1


def test_lost_singleton_race_keeps_already_running_status():
    assert _supervise(FakeProcess(daemon_launch.ALREADY_RUNNING), threading.Event()) == daemon_launch.ALREADY_RUNNING


def test_install_handlers_trap_stop_signals_and_restore():
    hits = []
    before = signal.getsignal(signal.SIGTERM)
    restore = dl._install_stop_handlers(lambda: hits.append(1))
    signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
    restore()
    assert hits == [1] and signal.getsignal(signal.SIGTERM) == before


# -- daemon_default wiring -------------------------------------------------------------
def test_boot_foreground_env_runs_supervised_and_child_never_sees_marker(tmp_path, monkeypatch):
    seen = {}
    child = FakeProcess(0)
    monkeypatch.setattr(daemon_launch, "launch_environment", lambda base: dict(base))
    code = daemon_default.run(
        ["--boot"], python="/py", root=tmp_path, running=lambda: False,
        env={dl.FOREGROUND_ENV: "1", "A": "1"},
        start=_fake_start(child, record=seen), attach=lambda **k: pytest.fail("attach"))
    assert code == dl.RESTART_STATUS
    assert dl.FOREGROUND_ENV not in seen["env"]
    assert seen["env"]["SMOOTHCAST_NO_BROWSER"] == "1" and seen["quiet"] is True


def test_boot_without_foreground_is_unchanged_and_detached(tmp_path):
    calls = []
    code = daemon_default.run(["--boot"], python="/py", root=tmp_path, env={},
                              running=lambda: False,
                              start=lambda command, **kw: calls.append(kw) or 0)
    assert code == 0 and len(calls) == 1 and daemon_spawn._attached is None


def test_foreground_flag_requires_boot(tmp_path):
    calls = []
    daemon_default.run(["--foreground"], python="/py", root=tmp_path, env={},
                       running=lambda: False, start=lambda c, **k: calls.append(1) or 0)
    assert daemon_spawn._attached is None and calls == [1]


def test_foreground_with_existing_daemon_is_already_running_not_attach(tmp_path, capsys):
    code = daemon_default.run(["--boot", "--foreground"], python="/py", root=tmp_path, env={},
                              running=lambda: True, attach=lambda **k: pytest.fail("attach"),
                              start=lambda *a, **k: pytest.fail("start"))
    assert code == daemon_launch.ALREADY_RUNNING
    assert "PIN" not in capsys.readouterr().err
