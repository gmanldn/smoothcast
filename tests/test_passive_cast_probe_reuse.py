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
