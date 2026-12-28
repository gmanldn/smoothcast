"""The mesh facade over real loopback sockets and threads (#405)."""
from __future__ import annotations

import json
import os
import platform
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_service as svc
import mesh_visibility as mv

LOOP = "127.0.0.1"


# Deadlines are ceilings, not delays: wait_for returns the moment the predicate
# holds. They are scaled up (floor 30 s) so a loaded CI host or a busy agent
# fleet (load average 40+) does not turn a slow thread start into a failure.
WAIT_FLOOR = 30.0


def wait_for(predicate, timeout=8.0):
    end = time.monotonic() + max(timeout, WAIT_FLOOR)
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def mesh_threads():
    return {t.name for t in threading.enumerate() if t.name.startswith("smoothcast-mesh")}


def fds():
    return len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else 0


def make(tmp_path, name, **kw):
    cfg = svc.MeshConfig(bind_ip=LOOP, name=name, version="1.2.0", enabled=True,
                         multicast=False, beacon_port=0, state_dir=tmp_path / name, **kw)
    return svc.MeshService(cfg)


def link(a, b):
    a._udp.stand_in_peers = [f"{LOOP}:{b._udp.port}"]
    b._udp.stand_in_peers = [f"{LOOP}:{a._udp.port}"]


@pytest.fixture
def pair(tmp_path):
    seen = {"tv": []}
    a = make(tmp_path, "alpha", discovery=lambda: list(seen["tv"]))
    b = make(tmp_path, "beta")
    assert a.start() and b.start()
    link(a, b)
    yield a, b, seen
    a.stop()
    b.stop()


# -- switches and settings --------------------------------------------------------

def test_disabled_service_opens_nothing(tmp_path):
    before = mesh_threads(), fds()
    s = svc.MeshService(svc.MeshConfig(bind_ip=LOOP, enabled=False, state_dir=tmp_path))
    assert s.start() is False and s.status()["state"] == "disabled"
    assert s.view is None and s.subscribe() is None and s.diagnostics()["state"] == "disabled"
    s.stop()
    s.set_clients([], [])
    s.discovery_changed()
    assert (mesh_threads(), fds()) == before
    assert not list(tmp_path.iterdir())


def test_settings_default_on_and_are_validated(tmp_path):
    # VISION: trusted home LAN — nodes join automatically, so the mesh and its
    # acquisition providers are on by default; only an explicit boolean false
    # (with the defaults marker) or malformed input turns them off.
    assert svc.load_settings(tmp_path / "missing.json") == {
        "enabled": True, "strict": False, "seeds": (),
        "remote_acquisition": True, "accept_acquisition": True}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mesh_enabled": True, "mesh_strict": "yes",
                                "mesh_seeds": ["192.168.1.4", "8.8.8.8", 5]}))
    got = svc.load_settings(path)
    assert got == {"enabled": True, "strict": False, "seeds": ("192.168.1.4",),
                   "remote_acquisition": True, "accept_acquisition": True}
    # A legacy default-off setting is retired on upgrade; the opt-out is only
    # honoured once the defaults have been applied.
    path.write_text(json.dumps({"mesh_remote_acquisition": False,
                                "mesh_accept_acquisition": False}))
    retired = svc.load_settings(path)
    assert retired["remote_acquisition"] is True and retired["accept_acquisition"] is True
    path.write_text(json.dumps({"acquisition_defaults_applied": True,
                                "mesh_remote_acquisition": False,
                                "mesh_accept_acquisition": False}))
    opted_out = svc.load_settings(path)
    assert opted_out["remote_acquisition"] is False
    assert opted_out["accept_acquisition"] is False
    path.write_text("[1,2")
    assert svc.load_settings(path)["enabled"] is True
    path.write_text(json.dumps({"mesh_enabled": False}))
    assert svc.load_settings(path)["enabled"] is False
    path.write_text(json.dumps({"mesh_enabled": "true"}))
    assert svc.load_settings(path)["enabled"] is False


def test_identity_is_persistent_private_and_self_healing(tmp_path):
    path = tmp_path / "d" / "mesh_identity.json"
    first = svc.load_identity(path)
    assert len(first) == 32 and svc.load_identity(path) == first
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    path.write_text("{bad")
    second = svc.load_identity(path)
    assert second != first and svc.load_identity(path) == second
    assert svc.new_identity(path) != second


# -- real two-node mesh -------------------------------------------------------------

def test_two_services_find_each_other_sync_targets_and_see_departures(pair):
    a, b, seen = pair
    assert wait_for(lambda: len(a.view.nodes) == 2 and len(b.view.nodes) == 2), (
        a.diagnostics(), b.diagnostics())
    assert a.view.node(a.node_id).platform == platform.system() or a.view.node(a.node_id).platform == "Unknown"
    assert b.view.node(b.node_id).platform == platform.system() or b.view.node(b.node_id).platform == "Unknown"
    assert a.view.fingerprint() != "" and {n.name for n in a.view.nodes} == {"alpha", "beta"}
    seen["tv"].append(mv.Discovered("tv-1", "cast", "Lounge TV", time.monotonic()))
    a.discovery_changed()
    assert wait_for(lambda: "tv-1" in {t.id for _n, t in b.view.targets()})
    a.set_clients([{"id": "p1", "name": "Sam", "online": True}],
                  [{"id": "ab12", "name": "Kitchen", "ready": True, "video": True,
                    "state": "idle"}])
    assert wait_for(lambda: any(t.id == "screen-ab12" for _n, t in b.view.targets()))
    own_a = b.view.node(a.node_id)
    assert wait_for(lambda: len(b.view.node(a.node_id).clients) == 2), own_a
    primaries = [s.status()["primary"] for s in (a, b)]
    assert wait_for(lambda: sorted(s.status()["primary"] for s in (a, b)) == [False, True])
    assert primaries is not None
    b.stop(graceful=True)
    assert wait_for(lambda: len(a.view.nodes) == 1, 6.0)
    assert b.status()["state"] == "stopped"


def test_diagnostics_are_redacted_and_report_health(pair):
    a, b, _ = pair
    assert wait_for(lambda: len(a.view.nodes) == 2)
    assert a.healthy() and b.healthy()

    def counted():
        snapshot = a.diagnostics()
        return (snapshot["bytes"]["sent"] > 0 and snapshot["bytes"]["received"] > 0
                and snapshot["beacon"]["received"] > 0 and snapshot["replication"]["syncs"] >= 1)

    # Transfer counters trail discovery on a slower host (hosted Windows); wait, then snapshot.
    assert wait_for(counted, 10.0), a.diagnostics()
    diag = a.diagnostics()
    text = json.dumps(diag)
    assert a.node_id not in text and b.node_id not in text and "alpha" not in text
    assert LOOP not in text
    assert diag["peers"] == 1 and diag["join_latency_s"] is not None
    assert diag["bytes"]["sent"] > 0 and diag["bytes"]["received"] > 0
    assert diag["beacon"]["received"] > 0 and diag["replication"]["syncs"] >= 1
    # Per-kind handler time (#1230): requests served by either node show up, and carry no ids.
    assert isinstance(diag["rpc"]["slow_handlers"], int)
    assert set(diag["rpc"]["queue_delay"]) <= {"urgent", "routine", "client", "client_probe"}
    assert wait_for(lambda: a.diagnostics()["rpc"]["handlers"] or b.diagnostics()["rpc"]["handlers"], 10.0)
    served = {**a.diagnostics()["rpc"]["handlers"], **b.diagnostics()["rpc"]["handlers"]}
    assert all(set(v) == {"count", "p95_ms", "max_ms"} and v["count"] > 0 for v in served.values())
    assert diag["control_timing"]["bucket_upper_ms"] == [10, 50, 100, 250]
    assert sum(diag["control_timing"]["histograms"]["normal_run"]["counts"]) > 0
    assert "smoothcast-mesh" in diag["threads"]
    assert any(t.startswith("smoothcast-mesh") for t in diag["threads"])


def test_health_probe_detects_an_exited_mesh_loop_without_changing_state(pair):
    from types import SimpleNamespace

    a, _b, _ = pair
    loop, thread = a._loop, a._loop._thread
    try:
        loop._thread = SimpleNamespace(is_alive=lambda: False)
        assert not a.healthy()
        assert a.status()["state"] == "running"
        assert a.status()["healthy"] is False
    finally:
        loop._thread = thread


def test_service_health_reports_live_but_stalled_loop(pair):
    import threading

    a, _b, _ = pair
    entered, release = threading.Event(), threading.Event()
    loop = a._loop

    def blocked():
        entered.set()
        release.wait(5)

    loop.call_soon_threadsafe(blocked)
    try:
        assert entered.wait(2)
        # Advance the progress age without a five-second test sleep.
        loop._last_progress -= 10
        assert loop._thread.is_alive()
        assert not a.healthy()
        assert a.status()["healthy"] is False
    finally:
        release.set()
    assert wait_for(a.healthy)


def test_a_lonely_node_hints_that_multicast_may_be_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "MULTICAST_HINT_S", 0.0)
    s = make(tmp_path, "solo")
    assert s.start()
    time.sleep(0.2)
    assert "Multicast may be blocked" in s.diagnostics()["multicast_hint"]
    s.stop()


def test_heartbeat_reports_the_first_node_up_and_stops_with_the_mesh(tmp_path):
    s = make(tmp_path, "solo")
    assert s.start()
    try:
        assert wait_for(lambda: (s.heartbeat_snapshot() or {}).get("state") == "up")
        beat = s.heartbeat_snapshot()
        assert beat["primary"]["self"] is True and beat["primary"]["name"] == "solo"
        assert beat["seq"] >= 1 and beat["activities"]
        assert "smoothcast-mesh-heartbeat" in mesh_threads()
    finally:
        s.stop()
    assert s.heartbeat_snapshot() is None
    assert wait_for(lambda: "smoothcast-mesh-heartbeat" not in mesh_threads())


# -- lifecycle, leaks, containment ---------------------------------------------------------

def test_repeated_start_stop_leaks_no_threads_or_sockets(tmp_path):
    baseline_threads, baseline_fds = mesh_threads(), fds()
    for _ in range(15):
        s = make(tmp_path, "cycle")
        assert s.start() and s.start() is True            # idempotent
        s.stop()
        s.stop()
    assert wait_for(lambda: mesh_threads() == baseline_threads)
    assert fds() <= baseline_fds + 2


def test_mesh_probe_uses_generation_runtime_and_delivers_on_loop(tmp_path, monkeypatch):
    service = make(tmp_path, "probe-runtime")
    try:
        assert service.start()
        runtime = service._probe_runtime
        assert runtime is not None
        result = (True, 7, "")
        delivered, called = [], threading.Event()
        monkeypatch.setattr(svc.mv, "connect_probe", lambda *_: result)
        future = service._thread_prober(
            mv.Discovered("probe", "cast", "Probe", time.monotonic(), probe=(LOOP, 8009)),
            lambda value: (delivered.append(value), called.set()))
        assert future is not None and called.wait(2.0)
        assert delivered == [result]
    finally:
        service.stop()
    assert service._probe_runtime is None
    assert runtime.shutdown(budget=0.1)


def test_probe_rejection_releases_observer_slot(tmp_path, monkeypatch):
    service = make(tmp_path, "probe-rejected")
    try:
        assert service.start()
        runtime = service._probe_runtime
        assert runtime is not None
        # Refuse admission without replacing the owned runtime: teardown must
        # still shut down the actual generation even if an assertion fails.
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "submit", lambda *_a, **_kw: None)
            delivered = []
            future = service._thread_prober(
                mv.Discovered("probe", "cast", "Probe", time.monotonic(), probe=(LOOP, 8009)),
                delivered.append)
            assert future is None
            assert delivered == [None]  # no observation, not a receiver failure
    finally:
        service.stop()
    assert service._probe_runtime is None
    assert runtime.shutdown(budget=0.1)


def test_probe_without_runtime_delivers_immediately(tmp_path):
    service = make(tmp_path, "probe-idle")
    delivered = []
    future = service._thread_prober(
        mv.Discovered("probe", "cast", "Probe", time.monotonic(), probe=(LOOP, 8009)),
        delivered.append)
    assert future is None
    assert delivered == [None]


def test_startup_failures_are_contained(tmp_path):
    bad = svc.MeshService(svc.MeshConfig(bind_ip="8.8.8.8", enabled=True, state_dir=tmp_path))
    assert bad.start() is False
    assert bad.status()["state"] == "unavailable" and "ValueError" in bad.status()["error"]
    nowhere = svc.MeshService(svc.MeshConfig(          # not an address of this machine
        bind_ip="10.254.254.254", enabled=True, multicast=False, state_dir=tmp_path / "two"))
    assert nowhere.start() is False and nowhere.status()["state"] == "unavailable"
    assert "OSError" in nowhere.status()["error"] or "Error" in nowhere.status()["error"]
    nowhere.stop()
    assert wait_for(lambda: not mesh_threads())


def test_an_exception_in_a_mesh_callback_does_not_stop_the_mesh(tmp_path):
    calls = {"n": 0}

    def exploding():
        calls["n"] += 1
        raise RuntimeError("boom")

    errors = []
    s = make(tmp_path, "boom", discovery=exploding, on_error=errors.append)
    assert s.start()
    s.discovery_changed()
    assert wait_for(lambda: s.errors >= 1 and errors)
    assert s.status()["state"] == "running" and calls["n"] >= 1
    s.set_clients([{"id": "x", "name": "Sam", "online": True}], [])
    time.sleep(0.2)
    assert s.status()["state"] == "running"
    s.stop()


def test_primary_listener_errors_reach_mesh_error_callback_and_continue(tmp_path):
    errors = []
    delivered = []
    service = make(tmp_path, "listener-error", on_error=errors.append)
    change = svc.mesh_roles.PrimaryChanged(None, "peer", "first")

    def broken_listener(_change):
        raise RuntimeError("primary listener failed")

    service.primary_listeners.extend([broken_listener, delivered.append])
    service._on_primary(change)

    assert service.errors == 1
    assert service.error == "RuntimeError: primary listener failed"
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
    assert delivered == [change]


def test_restart_on_a_new_interface_address_keeps_the_identity(tmp_path):
    s = make(tmp_path, "mover")
    assert s.start()
    identity = s.node_id
    # restart() refuses (never blocks) while the previous cache writer or heartbeat is
    # still winding down; a slow Windows runner can be in that window (#7489), so the
    # caller's real behaviour, retry, is what the test exercises.
    deadline = time.monotonic() + 15
    restarted = s.restart(LOOP)
    while not restarted and "still stopping" in str(s.error) and time.monotonic() < deadline:
        time.sleep(0.05)
        restarted = s.restart(LOOP)
    assert restarted, f"restart failed: state={s.state!r} error={s.error!r}"
    assert s.node_id == identity and s.status()["state"] == "running"
    s.stop()
    assert s.restart("8.8.8.8") is False and s.status()["state"] == "unavailable"


def test_core_restart_rejoins_with_a_new_boot_and_frees_the_old_listener(tmp_path):
    """#1230: a control-plane restart keeps identity, takes a new boot, and rejoins."""
    import socket
    a, b = make(tmp_path, "alpha"), make(tmp_path, "beta")
    assert a.start() and b.start()
    link(a, b)
    assert wait_for(lambda: len(a.view.nodes) == 2 and len(b.view.nodes) == 2)
    identity, old_port, old_boot = a.node_id, a._http.port, a.mesh_state.own.boot_id
    assert a.restart(LOOP), a.error
    link(a, b)
    assert a.node_id == identity and a.mesh_state.own.boot_id != old_boot
    assert a.status()["state"] == "running" and a._http.port != 0
    if a._http.port != old_port:
        with pytest.raises(OSError):
            socket.create_connection((LOOP, old_port), timeout=1).close()
    assert wait_for(lambda: len(a.view.nodes) == 2 and len(b.view.nodes) == 2)
    a.stop()
    b.stop()
    assert wait_for(lambda: not mesh_threads())


def test_cache_is_written_and_available_for_warm_start(pair, monkeypatch):
    a, b, _ = pair
    assert wait_for(lambda: len(a.view.nodes) == 2)
    a._loop.call_soon_threadsafe(a._save_cache)
    assert wait_for(lambda: a.cache.counts()["peers"] == 1)
    warm = a.warm_start()
    assert [p.name for p in warm.peers] == ["beta"] and warm.peers[0].cached


# -- app hook (cast_mesh) ------------------------------------------------------------------

class FakeRoom:
    def snapshot(self):
        return {"participants": [{"id": "p1", "name": "Sam", "online": True}]}


class FakeScreens:
    def snapshot(self):
        return [{"id": "ab12", "name": "TV", "ready": True, "video": True, "state": "idle"}]


class FakeServer:
    mesh_feed = None
    screens = FakeScreens()


class FakePortal:
    name = "smoothcast-test"
    port = 8123
    room = FakeRoom()
    server = FakeServer()


class FakeWindow:
    def __init__(self):
        self._portal = FakePortal()


def test_app_hook_is_inert_when_disabled_and_never_raises(monkeypatch, tmp_path):
    import cast_mesh
    monkeypatch.setattr(svc, "load_settings",
                        lambda path=None: {"enabled": False, "strict": False, "seeds": ()})
    window = FakeWindow()
    before = mesh_threads()
    ui_refreshes = []
    monkeypatch.setitem(sys.modules, "mesh_ui", SimpleNamespace(refresh=ui_refreshes.append))
    cast_mesh.start(window, LOOP)
    cast_mesh.push_clients(window)
    cast_mesh.stop(window)
    cast_mesh.stop(object())                      # no attributes at all
    cast_mesh.start(object(), LOOP)               # missing portal: still no raise
    assert getattr(window, "_mesh", None) is None and mesh_threads() == before
    assert ui_refreshes == []


class FakeEntry:
    def __init__(self):
        self.closed = False
        self.primary = None

    def apply(self, is_primary):
        self.primary = is_primary

    def close(self):
        self.closed = True


def test_app_hook_runs_the_mesh_attaches_the_feed_and_publishes_clients(monkeypatch, tmp_path):
    import cast_mesh
    monkeypatch.setattr(svc, "load_settings",
                        lambda path=None: {"enabled": True, "strict": False, "seeds": ()})
    monkeypatch.setattr(svc, "config_path", lambda: tmp_path / "config.json")
    window = FakeWindow()
    cast_mesh.start(window, LOOP)
    service = window._mesh
    assert wait_for(lambda: service.state in {"running", "unavailable"})
    if service.state == "running":
        assert wait_for(lambda: window._portal.server.mesh_feed is service.feed)
        cast_mesh.push_clients(window)
        assert wait_for(lambda: len(service.view.node(service.node_id).clients) == 2)
    cast_mesh.stop(window)
    assert window._mesh is None and window._portal.server.mesh_feed is None
    assert wait_for(lambda: not mesh_threads())


def test_stop_cancels_pending_mesh_start_scope(monkeypatch, tmp_path):
    import cast_mesh

    class Scope:
        cancelled = False

        def cancel(self):
            self.cancelled = True

    class Runtime:
        def __init__(self):
            self.scopes = []
            self.worker = None

        def scope(self, *, deadline):
            assert deadline in {10.0, 30.0}
            scope = Scope()
            self.scopes.append(scope)
            return scope

        def spawn_daemon(self, _name, scope, fn, *, thread_name, run_after_cancel=False):
            if run_after_cancel:
                fn(scope)
            else:
                assert thread_name == "smoothcast-mesh-start"
                self.worker = fn
                self.start_scope = scope
            return object()

        @staticmethod
        def submit(_work_class, scope, fn):
            raise AssertionError("essential cleanup must not use the network pool")

    class Service:
        def __init__(self, _config):
            self.state = "starting"
            self.node_id = "node"
            self.primary_listeners = []
            self.stopped = threading.Event()
            self.started = False

        def start(self):
            self.started = True
            return True

        def retire(self):
            pass

        def stop(self, **_kwargs):
            self.stopped.set()

    class Entry:
        def __init__(self, *_args):
            self.closed = threading.Event()

        def close(self):
            self.closed.set()

        def apply(self, _primary):
            pass

    runtime = Runtime()
    monkeypatch.setattr(cast_mesh.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(cast_mesh.mesh_service, "MeshService", Service)
    monkeypatch.setattr(cast_mesh.entry_name, "EntryName", Entry)
    monkeypatch.setattr(cast_mesh.mesh_service, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cast_mesh.mesh_service, "load_settings", lambda: {
        "enabled": True, "strict": False, "seeds": (),
        "remote_acquisition": False, "accept_acquisition": False,
    })

    window = FakeWindow()
    cast_mesh.start(window, LOOP)
    service, entry = window._mesh, window._entry_name
    cast_mesh.stop(window)
    assert runtime.start_scope.cancelled
    runtime.worker(runtime.start_scope)
    assert not service.started
    assert service.stopped.wait(2) and entry.closed.wait(2)
    assert window._mesh is None and window._mesh_start_scope is None


def test_mesh_reuses_an_app_owned_entry_name_and_never_closes_it(monkeypatch, tmp_path):
    import cast_mesh
    monkeypatch.setattr(svc, "load_settings",
                        lambda path=None: {"enabled": True, "strict": False, "seeds": ()})
    monkeypatch.setattr(svc, "config_path", lambda: tmp_path / "config.json")
    window = FakeWindow()
    entry = FakeEntry()
    window._entry_name = entry
    cast_mesh.start(window, LOOP)
    try:
        assert window._entry_name is entry
        assert window._mesh_entry_owned is False
    finally:
        cast_mesh.stop(window)
        assert window._entry_name is entry and not entry.closed
        assert wait_for(lambda: not mesh_threads())


def test_mesh_releases_only_the_entry_name_it_created(monkeypatch, tmp_path):
    import cast_mesh
    monkeypatch.setattr(svc, "load_settings",
                        lambda path=None: {"enabled": False, "strict": False, "seeds": ()})
    window = FakeWindow()
    window._entry_name = FakeEntry()
    window._mesh_entry_owned = True
    owned = window._entry_name
    cast_mesh.stop(window)
    assert window._entry_name is None
    assert wait_for(lambda: owned.closed)
    # Second stop with no leftovers is a harmless no-op.
    cast_mesh.stop(window)
    assert window._entry_name is None


def test_app_hook_advertises_only_enabled_local_link_workers(monkeypatch, tmp_path):
    import cast_mesh
    from types import SimpleNamespace

    monkeypatch.setattr(svc, "load_settings",
                        lambda path=None: {"enabled": True, "strict": False, "seeds": ()})
    monkeypatch.setattr(svc, "config_path", lambda: tmp_path / "config.json")
    window = FakeWindow()
    # Private fake server, not the shared class-level fixture.
    window._portal = SimpleNamespace(
        name="smoothcast-test", port=8123, room=FakeRoom(),
        server=SimpleNamespace(mesh_feed=None, screens=FakeScreens(),
                               link_jobs=SimpleNamespace(capabilities=lambda: {
                                   "youtube": True, "magnet": False})))
    cast_mesh.start(window, LOOP)
    service = window._mesh
    try:
        assert service.config.link_acquisition_sources == ("youtube",)
        assert wait_for(lambda: service.state == "running")
        capabilities = service.view.node(service.node_id).capabilities
        assert "acquire-youtube-local" in capabilities
        assert "acquire-magnet-local" not in capabilities
    finally:
        cast_mesh.stop(window)
        assert wait_for(lambda: not mesh_threads())


def test_app_hook_feeds_scanned_receivers_into_the_mesh(monkeypatch, tmp_path):
    import cast_mesh
    from types import SimpleNamespace as NS
    monkeypatch.setattr(svc, "load_settings",
                        lambda path=None: {"enabled": True, "strict": False, "seeds": ()})
    monkeypatch.setattr(svc, "config_path", lambda: tmp_path / "config.json")
    window = FakeWindow()
    window.devices = [NS(name="Lounge TV", host="127.0.0.1", port=1, uuid="u1", model="Chromecast")]
    window.dlna_devices = []
    cast_mesh.start(window, LOOP)
    service = window._mesh
    assert wait_for(lambda: service.state == "running")
    cast_mesh.push_clients(window)
    assert wait_for(lambda: "Lounge TV" in {t.name for _n, t in service.view.targets()})
    window.devices = []
    cast_mesh.push_clients(window)
    cast_mesh.stop(window)
    assert wait_for(lambda: not mesh_threads())


def test_app_hook_wires_remote_acquisition_only_when_opted_in_and_restores_on_stop(monkeypatch, tmp_path):
    import cast_mesh
    import mesh_acquisition_app
    import mesh_acquisition_bridge
    from types import SimpleNamespace

    class Local:
        def capabilities(self):
            return {"youtube": True, "magnet": False}

    def settings(remote):
        flags = {"remote_acquisition": remote, "accept_acquisition": remote}
        return lambda path=None: {"enabled": True, "strict": False, "seeds": (), **flags}

    monkeypatch.setattr(svc, "config_path", lambda: tmp_path / "config.json")
    for remote in (False, True):
        monkeypatch.setattr(svc, "load_settings", settings(remote))
        window = FakeWindow()
        jobs = SimpleNamespace(capabilities=lambda: {"youtube": True, "magnet": False},
                               provider=Local(), snapshot=lambda: [])
        window._portal = SimpleNamespace(name="smoothcast-test", port=8123, room=FakeRoom(),
                                         server=SimpleNamespace(mesh_feed=None, screens=FakeScreens(),
                                                                link_jobs=jobs))
        original = jobs.provider
        cast_mesh.start(window, LOOP)
        service = window._mesh
        try:
            assert wait_for(lambda: service.state == "running")
            capabilities = service.view.node(service.node_id).capabilities
            hint = mesh_acquisition_bridge.HINT in capabilities
            assert hint is remote
            assert (service.acquisition_bridge is not None) is remote
            assert isinstance(jobs.provider, mesh_acquisition_app.CompositeProvider) is remote
            background = service.diagnostics()["background_transfer"]
            assert (background is not None) is remote
            if remote:
                assert background["bytes_sent"] == 0
                assert background["rate_bytes_s"] is None
                sender = window._mesh_remote.server
                assert sender._control_pressure == service.control_pressure
                assert not sender._control_pressure()
                monkeypatch.setattr(service.membership, "control_pressure", lambda: True)
                assert sender._control_pressure()
        finally:
            cast_mesh.stop(window)
            assert wait_for(lambda: not mesh_threads())
        assert jobs.provider is original  # restored on stop


def test_restart_refuses_to_overlap_retired_mesh_thread(tmp_path, monkeypatch):
    from types import SimpleNamespace
    service = make(tmp_path, "retired")
    alive = [True]
    service._retired_thread = SimpleNamespace(is_alive=lambda: alive[0])
    builds = []
    monkeypatch.setattr(service, "_build", lambda: builds.append(True))
    assert not service.start()
    assert service.status()["state"] == "unavailable"
    assert "still stopping" in service.status()["error"]
    assert builds == []
    alive[0] = False
    assert service.start()
    assert builds == [True]


@pytest.mark.parametrize("state", ["stopped", "running"])
def test_delayed_identity_worker_cannot_restart_retired_generation(
        tmp_path, monkeypatch, state):
    service = make(tmp_path, "late-regen")
    old = object()
    service._loop = object() if state == "running" else None
    service._regen_loop = old
    service.state = state
    monkeypatch.setattr(service, "stop", lambda **_kw: pytest.fail("stale stop"))
    monkeypatch.setattr(service, "start", lambda: pytest.fail("stale start"))
    monkeypatch.setattr(svc, "new_identity", lambda _path: pytest.fail("stale identity write"))
    service._regenerate_worker(old)
    assert service._regen_loop is None
    assert service.state == state


@pytest.mark.parametrize("started", [True, False])
def test_a_fresh_identity_tells_the_owner_only_once_the_mesh_is_back(
        tmp_path, monkeypatch, started):
    service = make(tmp_path, "rebuilt")
    loop = service._loop = object()
    service.state = "running"
    order = []
    monkeypatch.setattr(service, "stop", lambda **_kw: order.append("stop"))
    monkeypatch.setattr(service, "start", lambda: order.append("start") or started)
    monkeypatch.setattr(svc, "new_identity", lambda _path: order.append("identity"))
    service.on_rebuilt = lambda: order.append("rebuilt")
    service._regenerate_worker(loop)
    assert order == ["stop", "identity", "start"] + (["rebuilt"] if started else [])


def test_roster_burst_coalesces_and_never_updates_new_generation(tmp_path):
    from types import SimpleNamespace
    service = make(tmp_path, "roster")
    callbacks, updates, refreshes = [], [], []
    old = SimpleNamespace(call_soon_threadsafe=callbacks.append)
    service._loop = old
    service.state = "running"
    service.replicator = SimpleNamespace(update=lambda **kw: updates.append(kw))
    service.observer = SimpleNamespace(changed=lambda: refreshes.append(True))
    for n in range(100):
        service.set_clients([], [{"id": "a", "name": str(n), "ready": True}])
    assert len(callbacks) == 1
    callbacks.pop()()
    assert service._screens[0]["name"] == "99"
    assert len(updates) == len(refreshes) == 1
    service.set_clients([], [{"id": "a", "name": "retired"}])
    service._loop = SimpleNamespace(call_soon_threadsafe=callbacks.append)
    service.set_clients([], [{"id": "b", "name": "current"}])
    assert len(callbacks) == 2
    callbacks.pop(0)()
    assert len(updates) == 1
    callbacks.pop(0)()
    assert len(updates) == 2
    assert service._screens[0]["name"] == "current"


def test_slow_cache_write_does_not_block_mesh_loop_or_overlap_restart(tmp_path, monkeypatch):
    service = make(tmp_path, "slow-cache")
    entered, release, progress = threading.Event(), threading.Event(), threading.Event()
    assert service.start()

    def blocked(_snapshot):
        entered.set()
        release.wait(10)

    monkeypatch.setattr(service.cache, "record_view", blocked)
    try:
        service._loop.call_soon_threadsafe(service._save_cache)
        assert entered.wait(2)
        service._loop.call_soon_threadsafe(progress.set)
        assert progress.wait(2)
        assert service.healthy()
        service.stop()
        assert service._retired_cache_writer is not None
        assert not service.start()
        assert "cache is still stopping" in service.error
    finally:
        release.set()
        service.stop()
        if service._retired_cache_writer is not None:
            assert service._retired_cache_writer.stop(timeout=2)
    assert service.start()
    service.stop()


def test_exited_loop_recovers_same_owner_and_rebinds_portal(tmp_path):
    import cast_mesh

    service = make(tmp_path, "recovery")
    window = FakeWindow()
    window._mesh = service
    window.session = object()
    session = window.session
    assert service.start()
    identity, old_loop, old_feed = service.node_id, service._loop, service.feed
    try:
        old_loop.stop()
        assert not service.healthy()
        assert cast_mesh.recover(window, service)
        assert wait_for(lambda: service.healthy() and service.feed is not old_feed
                        and window._portal.server.mesh_feed is service.feed), (
            "recovery stalled (#7535): healthy=%r error=%r attempts=%r future=%r "
            "feed_replaced=%r portal_bound=%r" % (
                service.healthy(), service.error, service._recovery_attempts,
                service._recovery_future, service.feed is not old_feed,
                window._portal.server.mesh_feed is service.feed))
        assert service.node_id == identity and service._loop is not old_loop
        assert window._mesh is service and window.session is session
        assert not cast_mesh.recover(window, service)
    finally:
        service.retire()
        if service._recovery_future is not None:
            service._recovery_future.result(timeout=8)
        service.stop()
        window._portal.server.mesh_feed = None


def test_recovery_is_single_flight_and_retirement_fences_late_start(tmp_path, monkeypatch):
    service = make(tmp_path, "recover-fence")
    entered, release = threading.Event(), threading.Event()
    ready = []

    def build():
        entered.set()
        release.wait(5)

    monkeypatch.setattr(service, "_build", build)
    try:
        assert service.request_recovery(lambda: ready.append(True))
        assert entered.wait(2)
        for _ in range(100):
            assert not service.request_recovery(lambda: ready.append(False))
        service.retire()
    finally:
        release.set()
        service._recovery_future.result(timeout=5)
    assert service._recovery_future.done()
    assert not ready
    assert not service.start()
    assert not service.request_recovery(lambda: ready.append(False))
    service.stop()


def test_failed_recovery_observes_backoff(tmp_path, monkeypatch):
    service = make(tmp_path, "backoff")
    now = [100.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(service, "start", lambda: False)
    assert service.request_recovery(lambda: pytest.fail("not recovered"))
    service._recovery_future.result(timeout=2)
    assert service._recovery_after == 101
    assert not service.request_recovery(lambda: pytest.fail("too soon"))
    now[0] = 101
    assert service.request_recovery(lambda: pytest.fail("not recovered"))
    service._recovery_future.result(timeout=2)
    assert service._recovery_after == 103


def test_restart_waits_for_retiring_heartbeat_generation(tmp_path, monkeypatch):
    service = make(tmp_path, "retiring-heartbeat")
    alive = [True]
    beat = SimpleNamespace(stop=lambda: not alive[0])
    # Property-like running flag is updated when the simulated sampler exits.
    beat.running = True
    service.heartbeat = beat
    service._teardown()
    assert service._retired_heartbeat is beat
    builds = []
    monkeypatch.setattr(service, "_build", lambda: builds.append(True))
    assert not service.start()
    assert "heartbeat is still stopping" in service.status()["error"]
    assert builds == []
    alive[0] = False
    beat.running = False
    assert service.start()
    assert service._retired_heartbeat is None
    assert builds == [True]


@pytest.mark.parametrize("closed", [False, True])
def test_mesh_cleanup_survives_cancelled_scope_and_closed_runtime(monkeypatch, closed):
    import cast_mesh
    import task_runtime
    from types import SimpleNamespace

    runtime = task_runtime.Runtime()
    if closed:
        assert runtime.shutdown()
    else:
        # Model cancellation before the cleanup thread's first instruction.
        original = runtime.scope

        def cancelled_scope(**kwargs):
            scope = original(**kwargs)
            scope.cancel()
            return scope

        monkeypatch.setattr(runtime, "scope", cancelled_scope)
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)

    def forbidden(*args, **kwargs):
        raise AssertionError("ordinary network pool cannot own essential teardown")

    monkeypatch.setattr(runtime, "submit", forbidden)
    stopped, entry_closed, remote_closed = (threading.Event() for _ in range(3))

    def remote_close():
        remote_closed.set()
        raise RuntimeError("injected independent close failure")

    def stop(*, graceful):
        assert not graceful
        stopped.set()

    owner = SimpleNamespace()
    try:
        cast_mesh._submit_mesh_cleanup(
            owner, SimpleNamespace(close=remote_close),
            SimpleNamespace(close=lambda: None), SimpleNamespace(close=entry_closed.set),
            SimpleNamespace(stop=stop), False)
        assert stopped.wait(2) and entry_closed.wait(2) and remote_closed.wait(2)
        assert wait_for(lambda: any(name == "mesh-acquisition-stop" and error == "RuntimeError"
                                    for name, error in runtime.errors))
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("stuck", [False, True])
def test_restart_waits_for_retired_cache_without_overlapping(tmp_path, monkeypatch, stuck):
    from types import SimpleNamespace

    service = make(tmp_path, "retiring-cache")
    joins, builds = [], []

    class WriterThread:
        alive = True

        def is_alive(self):
            return self.alive

        def join(self, timeout):
            joins.append(timeout)
            if not stuck:
                self.alive = False

    writer = SimpleNamespace(thread=WriterThread())
    monkeypatch.setattr(service, "stop", lambda **_: None)
    service._retired_cache_writer = writer
    service.state = "stopped"
    monkeypatch.setattr(service, "_build", lambda: builds.append(True))

    assert service.restart(LOOP) is not stuck
    assert joins == [1.0]
    assert builds == ([] if stuck else [True])
    if stuck:
        assert service._retired_cache_writer is writer
        assert "cache is still stopping" in service.error
    else:
        assert service._retired_cache_writer is None


def test_background_diagnostics_are_optional_live_and_redacted(pair):
    a, _, _ = pair
    assert a.diagnostics()["background_transfer"] is None
    sample = {"active_transfers": 1, "bytes_sent": 65536,
              "rate_bytes_s": 4194304, "pacing_wait_s": 0.25,
              "token": "private", "path": "/private/media"}
    a.config.background_diagnostics = lambda: sample
    assert a.diagnostics()["background_transfer"] == {
        "active_transfers": 1, "bytes_sent": 65536,
        "rate_bytes_s": 4194304, "pacing_wait_s": 0.25}
    sample["bytes_sent"] *= 2
    sample["rate_bytes_s"] = None
    assert a.diagnostics()["background_transfer"]["bytes_sent"] == 131072
    assert a.diagnostics()["background_transfer"]["rate_bytes_s"] is None
    for invalid in (True, -1, "1"):
        sample["active_transfers"] = invalid
        assert a.diagnostics()["background_transfer"] is None
    sample["active_transfers"] = 1
    sample["pacing_wait_s"] = float("nan")
    assert a.diagnostics()["background_transfer"] is None

    def broken():
        raise RuntimeError("private")
    a.config.background_diagnostics = broken
    diag = a.diagnostics()
    assert diag["background_transfer"] is None
    assert diag["state"] == "running"


def test_network_document_background_snapshot_follows_mesh_owner(pair):
    import cast_mesh
    import portal_pool
    from types import SimpleNamespace
    a, _, _ = pair
    window = FakeWindow()
    window._mesh = a
    server = window._portal.server = SimpleNamespace(
        mesh_feed=None, server_address=(LOOP, 8123),
        network_sampler=SimpleNamespace(sample=lambda address: {"available": False}))
    assert portal_pool.network_document(server)["background_transfer"] is None
    a.config.background_diagnostics = lambda: {
        "active_transfers": 2, "bytes_sent": 65536,
        "rate_bytes_s": 4194304, "pacing_wait_s": 1.25, "token": "private"}
    cast_mesh._attach_feed(window, a, window._portal)
    assert portal_pool.network_document(server)["background_transfer"] == {
        "active_transfers": 2, "bytes_sent": 65536,
        "rate_bytes_s": 4194304, "pacing_wait_s": 1.25}
    a.config.background_diagnostics = lambda: {"active_transfers": -1}
    assert portal_pool.network_document(server)["background_transfer"] is None
    cast_mesh.stop(window)
    assert server.mesh_background_snapshot is None
    assert portal_pool.network_document(server)["background_transfer"] is None
