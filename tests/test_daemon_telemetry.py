"""The windowless daemon feeds the developer telemetry ring like the GTK app (#3330).

Isolated HOME and install-state dir with the enrolment marker; the recorder's
30-second loop is never spawned (fake runtime), so nothing outlives a test or
touches a real store. Assertions go through ``publish_telemetry.snapshot`` —
what the ring would see — without any network or ``--publish``.
"""
import importlib.util
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

import command_trace
import daemon_telemetry
import headless_owner
import install_store
import local_api_transport as transport
import sc_core_daemon
import task_runtime
import version

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets")

spec = importlib.util.spec_from_file_location(
    "publish_telemetry", Path(__file__).resolve().parents[1] / "scripts/publish_telemetry.py")
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class _NoLoopRuntime:
    """Gives the recorder a scope but never runs its periodic loop."""

    def scope(self, deadline=None):
        return task_runtime.Scope(deadline)

    def spawn_daemon(self, *_args, **_kwargs):
        return None


@pytest.fixture
def enrolled(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # The product refuses this store to root; act as an ordinary user whoever runs the tests.
    monkeypatch.setattr(install_store, "_privileged_owner", lambda: None)
    monkeypatch.setattr(install_store, "_recorder", None)
    monkeypatch.setattr(daemon_telemetry, "_started", False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # restored after the test
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    # The trace ring is process-wide: earlier tests' traces must not leak into this sample.
    monkeypatch.setattr(command_trace, "_RECORDS", command_trace.OrderedDict())
    real_start = install_store.start_activity_recorder
    monkeypatch.setattr(install_store, "start_activity_recorder",
                        lambda **kw: real_start(runtime=_NoLoopRuntime(), **kw))
    monkeypatch.setattr(version, "RUNNING_REVISION", "e" * 40)
    monkeypatch.setattr(publisher.error_tail, "read_records", lambda _log: [])
    db = install_store.database_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    db.with_name("developer-telemetry.enabled").touch()
    return db


def _activity(db):
    return publisher.snapshot(db=db)["activity"]


def _started(db) -> bool:
    try:
        return install_store.activity_summary(path=db)["by_type"].get("application_start") == 1
    except sqlite3.Error:  # schema not committed yet
        return False


def _run_daemon(path, stop, db):
    """Start the daemon; return once its socket is up and its start row is committed."""
    done = []
    thread = threading.Thread(target=lambda: done.append(sc_core_daemon.run(path, stop)))
    thread.start()
    for _ in range(400):
        if path.exists() and _started(db):
            break
        time.sleep(0.05)
    return thread, done


def test_daemon_records_start_stop_and_control_api_timing(enrolled, short_ipc_path):
    path = short_ipc_path / "d" / "core.sock"
    stop = threading.Event()
    original_hook = sys.excepthook
    thread, done = _run_daemon(path, stop, enrolled)
    try:
        assert sys.excepthook is not original_hook  # uncaught crashes are logged, as in the window
        assert transport.request(path, "status", timeout=30)["ok"]
        assert transport.request(path, "pause", timeout=30)["ok"]  # refused (no receiver) but still timed
        install_store.flush_activity()
        assert _activity(enrolled) == {"application_start": 1}
        daemon_telemetry._sample_commands()  # what the recorder runs after each drain
    finally:
        stop.set()
        thread.join(60)
    assert done == [0]
    snap = publisher.snapshot(db=enrolled)
    assert snap["activity"] == {"application_start": 1, "application_stop": 1}
    traces = snap["command_timing"]["traces"]
    assert snap["command_timing"]["build_sha"] == "e" * 40
    assert any(t["source"] == "control_api" and t["action"] == "pause"
               and [s["stage"] for s in t["stages"]] == ["received", "completed"]
               for t in traces)
    assert not any(t["action"] == "status" for t in traces)  # status polls never flood the ring


def test_refused_duplicate_daemon_counts_no_start(enrolled, short_ipc_path):
    path = short_ipc_path / "d" / "core.sock"
    stop = threading.Event()
    thread, done = _run_daemon(path, stop, enrolled)
    try:
        assert sc_core_daemon.run(path, threading.Event()) == sc_core_daemon.ALREADY_RUNNING
    finally:
        stop.set()
        thread.join(60)
    assert done == [0]
    assert _activity(enrolled) == {"application_start": 1, "application_stop": 1}


def test_stop_without_a_start_records_nothing(enrolled):
    install_store.initialize(enrolled, record_start=False)  # an existing store, start failed
    daemon_telemetry.stop()
    assert _activity(enrolled) == {}


def test_unenrolled_daemon_keeps_counts_but_exports_no_command_timing(enrolled):
    enrolled.with_name("developer-telemetry.enabled").unlink()
    assert daemon_telemetry.start()
    with command_trace.scope("control_api", "stop"):
        pass
    daemon_telemetry._sample_commands()
    daemon_telemetry.stop()
    snap = publisher.snapshot(db=enrolled)
    assert snap["activity"] == {"application_start": 1, "application_stop": 1}
    assert snap["command_timing"] is None


class _Port:
    name = "Kitchen"

    def __init__(self, load_ok=True):
        self.load_ok = load_ok

    def load(self, media):
        return self.load_ok

    def stop(self):
        return True

    pause = resume = stop

    def seek(self, position):
        return True

    def set_volume(self, level):
        return True


def test_owner_counts_cast_start_stop_and_failures_like_gtk(enrolled):
    assert daemon_telemetry.start()
    owner = headless_owner.HeadlessOwner()
    owner.attach(_Port())
    assert owner.handle("play", {"media": "a.mp4"})["accepted"]
    assert owner.handle("stop", {})["accepted"]
    owner.detach()
    assert owner.attach(_Port(load_ok=False))
    assert not owner.handle("play", {"media": "b.mp4"})["accepted"]
    deferred = []
    spawned = headless_owner.HeadlessOwner(spawn=deferred.append)
    spawned.attach(_Port(load_ok=False))
    assert spawned.handle("play", {"media": "c.mp4"})["accepted"]  # accepted before LOAD
    deferred.pop()()                                                 # the LOAD then fails
    install_store.flush_activity()
    activity = _activity(enrolled)
    assert activity["cast_start"] == 3 and activity["cast_failed"] == 2
    assert install_store.activity_summary(path=enrolled)["by_type"]["cast_stop"] == 1


def test_stop_is_recorded_and_lock_released_when_ordered_shutdown_raises(
        enrolled, short_ipc_path, monkeypatch):
    # A raising shutdown step must not strand a counted start without its stop,
    # nor keep the per-user ownership lock until process exit.
    import owner_arbitration
    import sc_core_steps
    released = []
    real_release = owner_arbitration.release
    monkeypatch.setattr(owner_arbitration, "release", lambda fd: (released.append(fd), real_release(fd)))

    def boom(*_args, **_kwargs):
        raise RuntimeError("shutdown step failed")

    monkeypatch.setattr(sc_core_steps, "shutdown", boom)
    path = short_ipc_path / "d" / "core.sock"
    stop = threading.Event()
    stop.set()
    with pytest.raises(RuntimeError, match="shutdown step failed"):
        sc_core_daemon.run(path, stop)
    assert _activity(enrolled) == {"application_start": 1, "application_stop": 1}
    assert len(released) == 1
