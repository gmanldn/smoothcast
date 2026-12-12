"""#419: smoothcast.local follows the primary node; /nodes fallback page."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_mesh
import entry_name
import lan_guard
import mesh_roles
import mesh_service
from test_room_conformance import RoomHarness


class FakeZeroconf:
    registered: list = []
    taken: set = set()
    closed = 0

    def __init__(self, ip):
        self.ip = ip

    def register_service(self, info):
        if info.server.rstrip(".") in FakeZeroconf.taken:
            raise RuntimeError("name in use")
        FakeZeroconf.registered.append(info.server.rstrip("."))

    def unregister_service(self, info):
        FakeZeroconf.registered.remove(info.server.rstrip("."))

    def close(self):
        FakeZeroconf.closed += 1


def Info(type_, name, **kw):
    return SimpleNamespace(type=type_, name=name, **kw)


@pytest.fixture(autouse=True)
def reset():
    FakeZeroconf.registered, FakeZeroconf.taken, FakeZeroconf.closed = [], set(), 0


def make():
    return entry_name.EntryName("192.168.1.5", 8080, zeroconf_factory=FakeZeroconf, info_factory=Info)


def test_candidate_names_are_deterministic():
    assert entry_name.candidate_names() == [
        "smoothcast.local", "smoothcast-2.local", "smoothcast-3.local",
        "smoothcast-4.local", "smoothcast-5.local"]


def test_primary_claims_and_release_follows_the_role():
    entry = make()
    entry.apply(False)
    assert FakeZeroconf.registered == [] and entry.name is None
    entry.apply(True)
    assert FakeZeroconf.registered == ["smoothcast.local"] and entry.url == "http://smoothcast.local:8080/"
    entry.apply(True)                                  # idempotent
    assert FakeZeroconf.registered == ["smoothcast.local"]
    entry.apply(False)
    assert FakeZeroconf.registered == [] and entry.name is None and FakeZeroconf.closed == 1


def test_conflict_falls_back_to_the_next_name_and_is_reported():
    FakeZeroconf.taken = {"smoothcast.local", "smoothcast-2.local"}
    entry = make()
    entry.apply(True)
    assert entry.name == "smoothcast-3.local" and FakeZeroconf.registered == ["smoothcast-3.local"]


def test_all_names_taken_registers_nothing_and_cleans_up():
    FakeZeroconf.taken = set(entry_name.candidate_names())
    entry = make()
    entry.apply(True)
    assert entry.name is None and FakeZeroconf.registered == [] and FakeZeroconf.closed == 1


def test_failures_never_raise():
    def boom(ip):
        raise OSError("no multicast")

    entry = entry_name.EntryName("192.168.1.5", 80, zeroconf_factory=boom, info_factory=Info)
    entry.apply(True)
    entry.apply(False)
    entry.close()
    assert entry.name is None


def test_close_releases_the_name():
    entry = make()
    entry.apply(True)
    entry.close()
    assert FakeZeroconf.registered == [] and entry.name is None


def test_mesh_primary_change_notifies_listeners_and_isolates_failures():
    seen = []
    reported = []
    stub = SimpleNamespace(cache=None, errors=0, node_id="me", _cache_writer=None,
                           _on_error=reported.append,
                           primary_listeners=[
                               lambda c: seen.append(c.new), lambda c: 1 / 0])
    change = mesh_roles.PrimaryChanged(None, "me", "first")
    mesh_service.MeshService._on_primary(stub, change)
    assert seen == ["me"]
    assert len(reported) == 1 and isinstance(reported[0], ZeroDivisionError)


@pytest.mark.parametrize("host,ok", [
    ("smoothcast.local", True), ("smoothcast.local:8080", True), ("SmoothCast-3.local.", True),
    ("smoothcast-1.local", False), ("smoothcast.local.evil.com", False), ("evil.local", False),
    ("smoothcast.localx", False)])
def test_entry_host_matching(host, ok):
    assert lan_guard.is_entry_host(host) is ok


def test_portal_answers_to_numbered_entry_names_and_lists_nodes_safely():
    harness = RoomHarness(count=1)
    try:
        port = harness.server.server_address[1]
        harness.server.nodes_provider = lambda: [
            {"name": "<script>alert(1)</script>", "url": "http://192.168.1.9:80/"},
            {"name": "Bad", "url": "javascript:alert(1)"}, "junk"]
        from http.client import HTTPConnection
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/nodes", headers={"Host": f"smoothcast-2.local:{port}"})
        reply = conn.getresponse()
        text = reply.read().decode()
        assert reply.status == 200 and 'href="http://192.168.1.9:80/"' in text
        assert "<script>" not in text and "javascript:" not in text
        assert "&lt;script&gt;" in text
    finally:
        harness.close()


def test_portless_url_only_while_redirect_is_active():
    closed = []
    redirect = SimpleNamespace(active=True, close=lambda: closed.append(True))
    entry = entry_name.EntryName("192.168.1.5", 8080,
                                 zeroconf_factory=FakeZeroconf, info_factory=Info,
                                 redirect_factory=lambda *args: redirect)
    entry.apply(True)
    assert entry.url == "http://smoothcast.local/"
    redirect.active = False
    assert entry.url == "http://smoothcast.local:8080/"
    entry.close()
    assert closed == [True]


def test_failed_port_80_binding_keeps_explicit_port():
    def refused(*args):
        raise PermissionError("port 80")
    entry = entry_name.EntryName("192.168.1.5", 8080,
                                 zeroconf_factory=FakeZeroconf, info_factory=Info,
                                 redirect_factory=refused)
    entry.apply(True)
    assert entry.url == "http://smoothcast.local:8080/"
    entry.close()


def test_redirect_recovers_without_reclaiming_name_or_restarting_room():
    attempts, closed = [], []
    redirect = SimpleNamespace(active=True, close=lambda: closed.append(True))

    def bind(*args):
        attempts.append(args)
        return redirect if len(attempts) > 1 else None

    entry = entry_name.EntryName("192.168.1.5", 8080,
                                 zeroconf_factory=FakeZeroconf, info_factory=Info,
                                 redirect_factory=bind)
    entry.apply(True)
    assert entry.url == "http://smoothcast.local:8080/"
    with entry._lock:
        entry._try_redirect()
        entry._try_redirect()  # active listener is not replaced
    assert entry.url == "http://smoothcast.local/"
    assert len(attempts) == 2
    assert FakeZeroconf.registered == ["smoothcast.local"]
    entry.apply(False)
    with entry._lock:
        entry._try_redirect()  # no lease, no bind
    assert len(attempts) == 2 and closed == [True]
    assert entry.url is None


def test_release_cancels_retry_and_stale_worker_cannot_bind(monkeypatch):
    import task_runtime
    callbacks, attempts = [], []

    class Scope:
        cancelled = False

        def cancel(self):
            self.cancelled = True

        def wait(self, seconds):
            assert entry_name.REDIRECT_RETRY_S <= seconds <= entry_name.REDIRECT_MAX_RETRY_S
            return self.cancelled

    runtime = SimpleNamespace(scope=Scope,
                              spawn_daemon=lambda name, scope, fn: callbacks.append((scope, fn)) or object())
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    entry = entry_name.EntryName("192.168.1.5", 8080, redirect_factory=lambda *a: attempts.append(a))
    monkeypatch.setattr(entry, "_factories", lambda: (FakeZeroconf, Info))
    entry.apply(True)
    old_scope, old_fn = callbacks[0]
    entry.apply(False)
    assert old_scope.cancelled
    entry.apply(True)
    assert len(callbacks) == 2
    old_fn(old_scope)
    assert len(attempts) == 2  # only the two legitimate initial binds
    entry.close()
    assert callbacks[1][0].cancelled


def test_initial_mdns_failure_retries_under_same_primary_intent(monkeypatch):
    import task_runtime
    callbacks, errors, attempts = [], [], []

    class Scope:
        cancelled = False
        ticks = 0

        def cancel(self):
            self.cancelled = True

        def wait(self, seconds):
            assert entry_name.REDIRECT_RETRY_S <= seconds <= entry_name.REDIRECT_MAX_RETRY_S
            self.ticks += 1
            return self.cancelled or self.ticks > 2

    runtime = SimpleNamespace(scope=Scope,
                              spawn_daemon=lambda name, scope, fn: callbacks.append((scope, fn)) or object())
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(entry_name.error_log, "log", lambda msg, **kw: errors.append(kw["code"]))

    def factory(ip):
        attempts.append(ip)
        if len(attempts) <= 2:
            raise OSError("temporary discovery failure")
        return FakeZeroconf(ip)

    entry = entry_name.EntryName("192.168.1.5", 80)
    monkeypatch.setattr(entry, "_factories", lambda: (factory, Info))
    entry.apply(True)
    assert entry.name is None and len(callbacks) == 1
    scope, retry = callbacks[0]
    retry(scope)
    assert len(attempts) == 3
    assert entry.url == "http://smoothcast.local/"
    assert errors == ["entry.mdns.init_failed"]
    assert FakeZeroconf.registered == ["smoothcast.local"]
    entry.close()
    assert FakeZeroconf.registered == []


def test_demote_after_failed_claim_cancels_discovery_retry(monkeypatch):
    import task_runtime
    callbacks, attempts = [], []

    class Scope:
        cancelled = False

        def cancel(self):
            self.cancelled = True

        def wait(self, seconds):
            return self.cancelled

    runtime = SimpleNamespace(scope=Scope,
                              spawn_daemon=lambda name, scope, fn: callbacks.append((scope, fn)) or object())
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(entry_name.error_log, "log", lambda *a, **k: None)

    def factories():
        attempts.append(True)
        return None

    entry = entry_name.EntryName("192.168.1.5", 8080)
    monkeypatch.setattr(entry, "_factories", factories)
    entry.apply(True)
    scope, retry = callbacks[0]
    assert entry.name is None
    entry.apply(False)
    assert scope.cancelled
    retry(scope)
    assert attempts == [True]
    assert entry.url is None


class SlowZeroconf(FakeZeroconf):
    """A registration that takes as long as a bad network lets it."""
    gate = None
    entered = threading.Event()

    def register_service(self, info):
        SlowZeroconf.entered.set()
        SlowZeroconf.gate.wait(timeout=5)
        super().register_service(info)


def _slow_entry():
    SlowZeroconf.gate = threading.Event()
    SlowZeroconf.entered = threading.Event()
    return entry_name.EntryName("192.168.1.5", 8080, zeroconf_factory=SlowZeroconf, info_factory=Info)


def _until(predicate, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_mesh_primary_listener_does_not_wait_on_a_slow_mdns_registration():
    """The listener runs on the mesh control loop: a slow claim must not stall it (#5117)."""
    entry = _slow_entry()
    window = SimpleNamespace()
    service = SimpleNamespace(node_id="me")
    window._mesh = service
    listener = cast_mesh._follow_primary(window, service, entry)
    started = time.monotonic()
    listener(mesh_roles.PrimaryChanged(None, "me", "first"))
    assert time.monotonic() - started < 1.0, "the control-loop callback waited for mDNS"
    assert entry.name is None  # the claim is still in flight
    SlowZeroconf.gate.set()
    assert _until(lambda: entry.name is not None), "the claim never completed"
    entry.close()


def test_role_flips_during_a_slow_claim_end_in_the_latest_role():
    entry = _slow_entry()
    entry.follow(True)
    assert SlowZeroconf.entered.wait(5)  # the claim is registering right now
    started = time.monotonic()
    entry.follow(False)           # lost the lease while the claim was still registering
    assert time.monotonic() - started < 1.0, "a second request waited for the claim in flight"
    SlowZeroconf.gate.set()
    assert _until(lambda: entry._following is False)
    assert entry.name is None and FakeZeroconf.registered == []
    entry.follow(True)
    assert _until(lambda: entry.name is not None)
    entry.close()
    assert entry.name is None and FakeZeroconf.registered == []


def test_a_stale_listener_is_ignored_after_the_window_moved_on():
    entry = _slow_entry()
    SlowZeroconf.gate.set()
    window = SimpleNamespace(_mesh=SimpleNamespace())
    service = SimpleNamespace(node_id="me")
    cast_mesh._follow_primary(window, service, entry)(mesh_roles.PrimaryChanged(None, "me", "x"))
    time.sleep(0.2)
    assert entry.name is None and entry._following is False
