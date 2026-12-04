"""Offline foreground service contracts; no real daemon or receiver."""
from pathlib import Path
import signal
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT / "src"))
import daemon_launch
import daemon_service
import managed_startup


class Child:
    pid = 123
    code = None

    def __init__(self):
        self.events = []

    def poll(self):
        return self.code

    def terminate(self):
        self.events.append("terminate")
        self.code = -15

    def wait(self, timeout=None):
        self.events.append("wait")
        if self.code is None:
            self.code = 7
        return self.code


@pytest.fixture
def service(tmp_path, monkeypatch):
    child = Child()
    calls, handlers = [], {}
    monkeypatch.setattr(daemon_launch, "core_running", lambda: False)
    monkeypatch.setattr(daemon_launch, "launch_environment", dict)
    monkeypatch.setattr(daemon_launch, "wait_endpoint", lambda **kw: {"pid": child.pid, "url": "http://127.0.0.1:1/"})
    monkeypatch.setattr(daemon_launch, "announce", lambda endpoint, **kw: calls.append(("announce", kw)))
    monkeypatch.setattr(signal, "signal", lambda n, fn: handlers.setdefault(n, fn))

    def popen(command, **kw):
        calls.append(("popen", kw))
        return child

    monkeypatch.setattr(daemon_service.subprocess, "Popen", popen)

    def run(pending=None):
        return daemon_service.supervise(["fake"], cwd=tmp_path, env={"PYTHONPATH": "old"},
                                        opener=None, quiet=True, root=tmp_path, pending=pending)
    return child, calls, handlers, run


def test_foreground_tracks_child_until_exit_and_never_detaches(service):
    child, calls, _, run = service
    assert run() == 7
    assert child.events == ["wait"]
    kw = calls[0][1]
    assert "start_new_session" not in kw and "creationflags" not in kw
    assert kw["stdin"] == subprocess.DEVNULL
    assert kw["env"]["SMOOTHCAST_NO_BROWSER"] == "1"
    assert kw["env"]["SMOOTHCAST_LAUNCH"] == "daemon"
    assert "PYTHONPATH" not in kw["env"]
    assert calls[1] == ("announce", {"open_browser": False})


def test_existing_daemon_is_not_a_successful_service_start(service, monkeypatch):
    _, calls, _, run = service
    monkeypatch.setattr(daemon_launch, "core_running", lambda: True)
    assert run() == daemon_launch.ALREADY_RUNNING
    assert not calls


def test_other_endpoint_cannot_pass_readiness(service, monkeypatch):
    child, calls, _, run = service
    monkeypatch.setattr(daemon_launch, "wait_endpoint", lambda **kw: {"pid": 999})
    assert run() == 1
    assert child.events == ["terminate", "wait"]
    assert len(calls) == 1


def test_stop_forwards_signal_and_waits_for_child(service, monkeypatch):
    child, _, handlers, run = service
    def wait(**kw):
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        assert not kw["alive"]()
        return None
    monkeypatch.setattr(daemon_launch, "wait_endpoint", wait)
    assert run() == 0
    assert child.events == ["terminate"]


@pytest.mark.parametrize("accepted", [False, True])
def test_pending_activation_requires_exact_receipt(service, monkeypatch, accepted):
    child, calls, _, run = service
    adopted, observed = [], []
    monkeypatch.setattr(managed_startup, "adopt_pending", lambda *args: adopted.append(args))
    def acknowledge(root, txn, commit, ready, *, alive):
        assert alive()
        assert str(ready) == calls[0][1]["env"][managed_startup.READY_ENV]
        observed.append((txn, commit))
        return accepted
    monkeypatch.setattr(managed_startup, "await_acknowledgement", acknowledge)
    pending = ("txn", "a" * 40)
    assert run(pending) == (7 if accepted else 1)
    assert adopted[0][1:] == pending and observed == [pending]
    assert child.events == (["wait"] if accepted else ["terminate", "wait"])
