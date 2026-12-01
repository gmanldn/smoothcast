"""The always-on sc-core coordinator: light, bounded, self-healing, GTK-free."""
from __future__ import annotations

import pytest

import sc_core


@pytest.fixture(autouse=True)
def _no_real_lan(monkeypatch):
    # Never let a real ScCore open sockets or start a real mesh in unit tests.
    monkeypatch.setattr(sc_core.lan_interfaces, "select_private_lan_ip", lambda: None)


@pytest.fixture(autouse=True)
def _no_real_liveness(monkeypatch):
    # The always-up heartbeat (#1993) spawns its own thread and writes a file;
    # neutralise it here unless a test drives it explicitly.
    monkeypatch.setattr(sc_core.core_liveness, "start", lambda **_kwargs: None)
    monkeypatch.setattr(sc_core.core_liveness, "stop", lambda: None)


class FakeMesh:
    def __init__(self, state="running", beat=None):
        self.state = state
        self._beat = beat or {}

    def status(self):
        return {"state": self.state}

    def heartbeat_snapshot(self):
        return self._beat


class FakeWindow:
    def __init__(self, mesh=None):
        self._mesh = mesh
        self._closing = False
        self.session = None
        self.tracker = None
        self.external = False


def core(window, *, address="192.168.1.10", clock=None, starts=None):
    calls = starts if starts is not None else []
    return sc_core.ScCore(
        window,
        clock=clock or (lambda: 100.0),
        wall=lambda: 1_700_000_000.0,
        resolve=lambda: address,
        mesh_start=lambda win, addr: calls.append((win, addr)),
    )


def test_core_starts_the_mesh_when_it_is_down():
    window = FakeWindow(mesh=None)
    calls: list = []
    c = core(window, starts=calls)
    c.tick()
    assert calls == [(window, "192.168.1.10")]
    snap = c.snapshot()
    assert snap["address"] == "192.168.1.10"
    assert snap["seq"] == 1
    assert snap["mesh"]["state"] == "off"


def test_core_never_restarts_a_running_mesh():
    window = FakeWindow(mesh=FakeMesh(state="running"))
    calls: list = []
    core(window, starts=calls).tick()
    assert calls == []


def test_core_restarts_a_stopped_mesh():
    window = FakeWindow(mesh=FakeMesh(state="stopped"))
    calls: list = []
    core(window, starts=calls).tick()
    assert len(calls) == 1


def test_core_is_dormant_without_a_private_lan():
    window = FakeWindow(mesh=None)
    calls: list = []
    c = core(window, address=None, starts=calls)
    c.tick()
    assert calls == []
    assert c.snapshot()["address"] is None


def test_core_never_raises_and_counts_a_failing_resolver():
    def boom():
        raise OSError("no interfaces")

    c = sc_core.ScCore(FakeWindow(), clock=lambda: 1.0, resolve=boom,
                       mesh_start=lambda win, addr: None)
    c.tick()                                   # must not raise
    assert c.errors == 1 and "OSError" in c.last_error


def test_snapshot_is_bounded_and_reports_web_clients():
    beat = {"nodes": 3, "targets": 9, "targets_ready": 4, "clients": 7,
            "activities": ["a", "b", "c", "d", "e", "f"]}
    window = FakeWindow(mesh=FakeMesh(beat=beat))
    c = core(window)
    c.tick()
    mesh = c.snapshot()["mesh"]
    assert (mesh["nodes"], mesh["receivers"], mesh["receivers_ready"],
            mesh["clients"]) == (3, 9, 4, 7)
    assert mesh["activities"] == ["a", "b", "c", "d"]     # MAX_ACTIVITIES cap


def test_cast_summary_reads_the_published_status_only():
    class Status:
        def read(self):
            return {"active": True, "state": "PLAYING", "mode": "transcode",
                    "target": "Lounge TV", "path": "/private/x.mkv"}

    window = FakeWindow()
    window._core_status = Status()
    c = core(window)
    c.tick()
    cast = c.snapshot()["cast"]
    assert cast == {"active": True, "state": "PLAYING", "mode": "transcode",
                    "target": "Lounge TV"}                 # never a path


def test_core_never_touches_playback():
    window = FakeWindow()
    session = object()
    tracker = object()
    window.session, window.tracker = session, tracker
    c = core(window)
    c.tick()
    assert window.session is session and window.tracker is tracker


def test_start_is_idempotent_and_stop_joins_the_thread():
    window = FakeWindow()
    c = core(window)
    c.start()
    first = c._thread
    assert c.running is True
    assert c.start() is c and c._thread is first      # no second thread
    c.stop()
    assert c.running is False


def test_module_helpers_attach_and_detach_the_coordinator():
    window = FakeWindow()
    sc_core.stop(window)                              # idempotent before start
    started = sc_core.start(window)
    assert window._sc_core is started and started.running is True
    assert sc_core.snapshot(window) is not None
    sc_core.stop(window)
    assert getattr(window, "_sc_core", None) is None
    assert sc_core.snapshot(window) is None


def test_core_thread_is_a_daemon():
    window = FakeWindow()
    c = core(window)
    c.start()
    try:
        assert c._thread is not None and c._thread.daemon is True
        assert c._thread.name == "smoothcast-sc-core"
    finally:
        c.stop()


def test_core_delegates_recovery_without_replacing_owner():
    class Recoverable(FakeMesh):
        def __init__(self):
            super().__init__("unavailable")
            self.requests = 0

        def request_recovery(self, callback):
            self.requests += 1
            return True

    service = Recoverable()
    window = FakeWindow(mesh=service)
    calls = []
    c = core(window, starts=calls)
    c.tick()
    assert service.requests == 1
    assert window._mesh is service and calls == []


def test_snapshot_nested_values_are_detached():
    c = core(FakeWindow(mesh=FakeMesh(beat={"activities": ["playing"]})))
    c.tick()
    first = c.snapshot()
    first["mesh"]["activities"].clear()
    first["cast"]["active"] = True
    assert c.snapshot()["mesh"]["activities"] == ["playing"]
    assert c.snapshot()["cast"]["active"] is False


def test_timed_out_stop_does_not_replace_live_coordinator(monkeypatch):
    import threading

    window = FakeWindow()
    c = core(window)
    entered = threading.Event()
    release = threading.Event()
    original = c.tick

    def blocked_tick():
        entered.set()
        release.wait(5)

    monkeypatch.setattr(sc_core, "JOIN_TIMEOUT_S", 0.01)
    window._sc_core = c
    c.start()
    thread = c._thread
    try:
        c.tick = blocked_tick
        assert entered.wait(4)
        sc_core.stop(window)
        assert sc_core.start(window) is c
        assert c.running and c._thread is thread
        assert window._sc_core is c
    finally:
        release.set()
        if thread is not None:
            thread.join(2)
        c.tick = original
        sc_core.stop(window)
    assert window._sc_core is None


def test_concurrent_module_starts_share_one_generation():
    from concurrent.futures import ThreadPoolExecutor
    import threading

    window = FakeWindow()
    barrier = threading.Barrier(8)

    def attach():
        barrier.wait(timeout=3)
        return sc_core.start(window)

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(attach) for _ in range(8)]
            owners = [future.result(timeout=5) for future in futures]
        assert all(owner is owners[0] for owner in owners)
        assert owners[0].running
        assert sc_core.start(window) is owners[0]
        assert owners[0].seq == 1
    finally:
        sc_core.stop(window)


def test_explicit_stop_allows_new_generation():
    window = FakeWindow()
    first = sc_core.start(window)
    try:
        sc_core.stop(window)
        assert not first.running
        second = sc_core.start(window)
        assert second is not first and second.running
    finally:
        sc_core.stop(window)


def test_process_neutral_ports_do_not_require_window():
    starts = []
    closing = [False]
    mesh = {"state": "running", "activities": ["playing"]}
    cast = {"active": True}
    ports = sc_core.CorePorts(lambda: closing[0], starts.append,
                             lambda: mesh, lambda: cast)
    c = sc_core.ScCore(ports=ports, resolve=lambda: "192.168.1.10")
    c.tick()
    assert starts == ["192.168.1.10"]
    mesh["activities"].clear()
    cast["active"] = False
    assert c.snapshot()["mesh"]["activities"] == ["playing"]
    assert c.snapshot()["cast"]["active"] is True
    closing[0] = True
    c.tick()
    assert len(starts) == 1


def test_core_requires_exactly_one_adapter():
    ports = sc_core.CorePorts(lambda: False, lambda _: None, dict, dict)
    with pytest.raises(ValueError):
        sc_core.ScCore()
    with pytest.raises(ValueError):
        sc_core.ScCore(FakeWindow(), ports=ports)


def test_starting_the_core_attaches_the_liveness_heartbeat(monkeypatch):
    calls: list = []
    monkeypatch.setattr(sc_core.core_liveness, "start",
                        lambda **kwargs: calls.append(("start", kwargs)))
    monkeypatch.setattr(sc_core.core_liveness, "stop", lambda: calls.append(("stop",)))
    c = core(FakeWindow())
    c.start()
    try:
        assert calls and calls[0][0] == "start"
        assert "heartbeat_path" in calls[0][1]          # a file an external supervisor reads
    finally:
        c.stop()
    assert ("stop",) in calls

