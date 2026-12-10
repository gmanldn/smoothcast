"""Compatibility mirror must not turn stale cache into reachability."""
from types import SimpleNamespace
import sys
import time
import castctl


def test_mirror_evidence_lifecycle(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    backend = castctl.CattBackend()
    mirror = backend._mirror
    host = "192.168.0.160"
    calls = []
    receiver = SimpleNamespace(socket_client=SimpleNamespace(is_connected=True),
                               disconnect=lambda **kw: calls.append("disconnect"))
    monkeypatch.setitem(sys.modules, "pychromecast", SimpleNamespace(
        get_chromecast_from_host=lambda *a, **kw: receiver))
    monkeypatch.setattr(mirror, "_observe", lambda *a, **kw: {"app_id": "external"})
    assert not backend.passive_reachable(host, 8009)
    assert mirror.info(host, 2)
    assert not backend.passive_reachable(host, 8009)
    assert mirror.info(host, 2)
    assert backend.passive_reachable(host, 8009)
    assert not backend.passive_reachable(host, 8010)
    assert not backend.passive_reachable("192.168.0.161", 8009)
    assert not calls
    clock[0] += 31
    assert not backend.passive_reachable(host, 8009)
    assert mirror.info(host, 2)
    receiver.socket_client.is_connected = False
    assert not backend.passive_reachable(host, 8009)
    receiver.socket_client.is_connected = True
    assert mirror.info(host, 2)
    mirror.forget(host)
    assert not backend.passive_reachable(host, 8009)
    assert mirror.info(host, 2)
    assert mirror.info(host, 2)
    mirror.close()
    assert not backend.passive_reachable(host, 8009)
