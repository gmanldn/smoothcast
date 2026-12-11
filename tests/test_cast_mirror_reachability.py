"""Compatibility mirror must not turn stale cache into reachability."""
from types import SimpleNamespace
import sys
import time
import castctl

# Capture at collection, before the autouse socket guard replaces the method.
_REAL_INFO = castctl._StatusMirror.info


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
    # Only this instance has a fake constructor and a fake observation path.
    # Leave the global autouse network guard in force for every other instance.
    monkeypatch.setattr(mirror, "info", _REAL_INFO.__get__(mirror))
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
    # An unacknowledged status must revoke evidence, even on a live socket.
    monkeypatch.setattr(mirror, "_observe", lambda *a, **kw: None)
    assert mirror.info(host, 2) is None
    assert not backend.passive_reachable(host, 8009)
    assert calls
    mirror.close()
    assert not backend.passive_reachable(host, 8009)
    released = list(calls)
    assert mirror.info(host, 2) is None
    assert calls == released
