"""Passive reachability evidence never sends a receiver command."""
from types import SimpleNamespace
import time

from pychromecast_backend import PyChromecastBackend
from cast_contract import Device


def test_passive_evidence_requires_fresh_connected_exact_endpoint(monkeypatch):
    backend = PyChromecastBackend(discover=lambda **kw: None,
                                   connect_from_host=lambda *a, **kw: None)
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    receiver = SimpleNamespace()
    backend._casts["id"] = receiver
    backend._devices["id"] = Device(name="TV", host="192.168.0.160", port=8009, uuid="id")
    assert not backend.passive_reachable("192.168.0.160", 8009)
    backend._connection_state["id"] = "CONNECTED"
    assert not backend.passive_reachable("192.168.0.160", 8009)
    backend._publish("id", {"player_state": "PLAYING"}, connection=receiver)
    assert backend.passive_reachable("192.168.0.160", 8009)
    assert not backend.passive_reachable("192.168.0.160", 8010)
    assert not backend.passive_reachable("192.168.0.161", 8009)
    now[0] += 31
    assert not backend.passive_reachable("192.168.0.160", 8009)
    backend._publish("id", {"player_state": "PLAYING"}, connection=receiver)
    backend._connection_changed("id", "DISCONNECTED", receiver)
    assert not backend.passive_reachable("192.168.0.160", 8009)
    backend._connection_state["id"] = "CONNECTED"
    assert not backend.passive_reachable("192.168.0.160", 8009)
    backend._publish("id", {"player_state": "PLAYING"}, connection=receiver)
    backend._casts["id"] = object()
    assert not backend.passive_reachable("192.168.0.160", 8009)
    backend._closed = True
    assert not backend.passive_reachable("192.168.0.160", 8009)


def test_mesh_probe_reuses_only_cast_evidence(monkeypatch):
    from concurrent.futures import Future
    import mesh_service
    import mesh_visibility as mv

    class Runtime:
        def scope(self, **kwargs):
            return SimpleNamespace(cancelled=False)

        def submit(self, lane, scope, work):
            future = Future()
            future.set_result(work(scope))
            return future

    service = SimpleNamespace(
        _loop=SimpleNamespace(call_soon_threadsafe=lambda fn: fn()),
        _probe_runtime=Runtime(), state="running")
    calls, results = [], []
    monkeypatch.setattr(mesh_service.castctl, "passive_reachable", lambda *args: True)
    monkeypatch.setattr(mv, "connect_probe", lambda *args: calls.append(args) or (True, 8, ""))
    def probe(kind):
        item = mv.Discovered("id", kind, "TV", 0, probe=("192.168.0.160", 8009))
        mesh_service.MeshService._thread_prober(service, item, results.append)
    probe("cast")
    assert results == [(True, None, "")] and not calls
    probe("dlna")
    monkeypatch.setattr(mesh_service.castctl, "passive_reachable", lambda *args: False)
    probe("cast")
    assert results == [(True, None, ""), (True, 8, ""), (True, 8, "")]
    assert calls == [("192.168.0.160", 8009)] * 2
