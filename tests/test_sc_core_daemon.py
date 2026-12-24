import sys
import threading
import time

import pytest

import local_api_transport as transport
import sc_core_daemon as daemon

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets")


def test_socket_path_prefers_runtime_dir():
    assert str(daemon.socket_path({"XDG_RUNTIME_DIR": "/run/user/1"})) == "/run/user/1/smoothcast/core.sock"


def test_long_runtime_dir_falls_back_to_a_short_private_path():
    long = "/run/user/1/" + "x" * 120
    path = str(daemon.socket_path({"XDG_RUNTIME_DIR": long}))
    assert path.startswith("/tmp/smoothcast-") and len(path) < 100


def test_daemon_serves_status_refuses_playback_and_stops_cleanly(short_ipc_path):
    path = short_ipc_path / "d" / "core.sock"
    stop = threading.Event()
    done = []
    t = threading.Thread(target=lambda: done.append(daemon.run(path, stop)))
    t.start()
    try:
        for _ in range(100):
            if path.exists():
                break
            time.sleep(0.05)
        status = transport.request(path, "status")
        assert status["ok"] and "epoch" in status["result"]
        play = transport.request(path, "play", {"media": "a.mp4"})
        assert play["result"] == {"accepted": False, "reason": "no_receiver_owner", "command": "play"}
    finally:
        stop.set()
        t.join(10)
    assert done == [0] and not path.exists()


def test_handler_routes_playback_to_attached_owner_and_status_has_room():
    import headless_owner
    import sc_core

    class Rx:
        name = "fake"
        def load(self, media): return True
        pause = resume = stop = lambda self: True
        seek = set_volume = lambda self, v: True

    owner = headless_owner.HeadlessOwner(port=Rx())
    stop = threading.Event()
    core = sc_core.ScCore(ports=daemon.make_ports(stop)).start()
    try:
        handle = daemon.make_handler(core, owner)
        assert handle("play", {"media": "a.mp4"}) == {"accepted": True, "command": "play"}
        room = handle("status", {})["room"]
        assert room["playback"]["status"] == "playing" and room["receiver"] == "fake"
    finally:
        core.stop()


def _spawn_core(runtime_dir, state_dir=None):
    import os
    import subprocess
    from pathlib import Path

    src = Path(daemon.__file__).resolve().parent
    env = {**os.environ, "XDG_RUNTIME_DIR": str(runtime_dir), "PYTHONPATH": str(src)}
    if state_dir is not None:
        env["XDG_STATE_HOME"] = str(state_dir)
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    return subprocess.Popen([sys.executable, str(src / "sc_core_daemon.py")], env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def _await_status(path, proc, seconds=20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        assert proc.poll() is None, proc.stderr.read()
        try:
            reply = transport.request(path, "status", timeout=1.0)
            if reply.get("ok"):
                return reply
        except OSError:
            pass
        time.sleep(0.05)
    raise AssertionError("core never answered status")


def test_repeated_stop_signals_through_teardown_still_exit_cleanly():
    """SIGTERM then SIGINT every 20 ms until exit: teardown must not die from SIG_DFL (#3292)."""
    import shutil
    import signal as _signal
    import tempfile

    tmp_path = tempfile.mkdtemp(prefix="scc", dir="/tmp")  # short: AF_UNIX path limit
    path = daemon.socket_path({"XDG_RUNTIME_DIR": tmp_path})
    proc = _spawn_core(tmp_path)
    try:
        _await_status(path, proc, seconds=45.0)
        proc.send_signal(_signal.SIGTERM)
        deadline = time.monotonic() + 30
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                proc.send_signal(_signal.SIGINT)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        assert proc.wait(10) == 0, proc.stderr.read()
        assert not path.exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
        proc.stdout.close()
        proc.stderr.close()
        shutil.rmtree(tmp_path, ignore_errors=True)


def test_process_harness_duplicate_launch_refused_then_crash_leaves_recoverable_stale_socket():
    import shutil
    import signal as _signal
    import tempfile

    tmp_path = tempfile.mkdtemp(prefix="scc", dir="/tmp")  # short: AF_UNIX path limit
    path = daemon.socket_path({"XDG_RUNTIME_DIR": tmp_path})
    state = f"{tmp_path}/state"  # private ShutdownLedger for this harness
    first = _spawn_core(tmp_path, state)
    procs = [first]
    try:
        epoch = _await_status(path, first)["result"]["epoch"]
        second = _spawn_core(tmp_path, state)
        procs.append(second)
        assert second.wait(20) == daemon.ALREADY_RUNNING
        assert "already running" in second.stderr.read()
        assert _await_status(path, first)["result"]["epoch"] == epoch  # owner untouched

        first.send_signal(_signal.SIGKILL)  # crash: socket file is left behind
        first.wait(10)
        assert path.is_socket()
        third = _spawn_core(tmp_path, state)
        procs.append(third)
        assert _await_status(path, third)["ok"]
        third.send_signal(_signal.SIGTERM)
        assert third.wait(20) == 0
        assert not path.exists()
        # The killed run is counted unclean on the next start; the refused duplicate
        # never touched the ledger; the SIGTERM exit is recorded clean (#465, #2007).
        import paths
        import shutdown_plan
        from pathlib import Path
        ledger = shutdown_plan.ShutdownLedger(Path(state) / paths.APP_DIR / "shutdown.json")
        data = ledger._read()
        assert (data["state"], data["clean"], data["unclean"]) == ("clean", 0, 1)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(10)
            proc.stdout.close()
            proc.stderr.close()
        shutil.rmtree(tmp_path, ignore_errors=True)


def _signal_again_at_every_line(handler):
    """Run *handler* as a signal would, delivering it again before every line it executes."""
    def again(frame, event, arg):
        if event == "line":
            handler()  # untraced: CPython does not trace calls made by a trace function
        return again

    def first() -> None:
        sys.settrace(again)
        try:
            handler()
        finally:
            sys.settrace(None)

    thread = threading.Thread(target=first, daemon=True)  # a deadlock must not hang the run
    thread.start()
    thread.join(5)
    return not thread.is_alive()


def test_a_stop_signal_arriving_inside_the_stop_handler_cannot_deadlock(monkeypatch):
    """A second signal during ``stop.set()`` used to block the main thread for good (#9136)."""
    handlers, seen = [], []
    monkeypatch.setattr(daemon.signal, "signal", lambda n, h: handlers.append(h))
    monkeypatch.setattr(daemon, "run", lambda stop=None: seen.append(stop) or 0)
    assert daemon.main() == 0
    assert _signal_again_at_every_line(lambda: handlers[0](2, None))
    assert seen[0].is_set() and seen[0].wait(1.0)


def test_a_stop_signal_arriving_inside_the_supervisor_handler_cannot_deadlock(tmp_path):
    import daemon_service

    callbacks = []

    def install(callback):
        callbacks.append(callback)
        return lambda: None

    def start(command, **_):
        assert _signal_again_at_every_line(callbacks[0])
        return 7

    assert daemon_service.run_foreground(start, [], cwd=tmp_path, env={}, opener=None,
                                         quiet=True, install=install) == 7
