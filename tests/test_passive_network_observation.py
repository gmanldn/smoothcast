"""Background network observation must never fall back to command helpers."""
from types import SimpleNamespace
import castctl
import network_activity
import pytest


@pytest.mark.parametrize("result", [None, {"player_state": "PLAYING", "title": "External"}])
def test_compatibility_observation_uses_only_shared_mirror(monkeypatch, result):
    backend = castctl.CattBackend()
    calls = []
    monkeypatch.setattr(backend._mirror, "info",
                        lambda host, timeout: calls.append((host, timeout)) or result)
    monkeypatch.setattr(backend, "info", lambda *a, **kw: pytest.fail("general status fallback"))
    monkeypatch.setattr(castctl, "_catt_info", lambda *a, **kw: pytest.fail("catt helper"))
    monkeypatch.setattr(backend, "refreshed_route", lambda *a: pytest.fail("rediscovery"))
    monkeypatch.setattr(castctl, "_backend", backend)
    assert castctl.observe_discovered("192.168.0.160", timeout=10) == result
    assert calls == [("192.168.0.160", 4.0)]
    assert castctl.observe_discovered("8.8.8.8", timeout=10) is None
    assert castctl.observe_discovered("192.168.0.160", timeout=0.1) is None
    assert len(calls) == 1


def test_network_snapshot_uses_passive_observation_by_default(monkeypatch):
    backend = castctl.CattBackend()
    calls = []
    monkeypatch.setattr(castctl, "_backend", backend)
    monkeypatch.setattr(backend, "info", lambda *a, **kw: pytest.fail("general status fallback"))
    monkeypatch.setattr(backend._mirror, "info", lambda host, timeout:
                        calls.append(host) or {"player_state": "PLAYING", "title": "External"})
    devices = [SimpleNamespace(host="192.168.0.160", name="TV"),
               SimpleNamespace(host="192.168.0.160", name="Duplicate")]
    rows = network_activity.snapshot(devices, [])
    assert calls == ["192.168.0.160"]
    assert len(rows) == 1 and rows[0]["title"] == "External"


def test_backend_without_passive_observation_keeps_its_existing_status_read(monkeypatch):
    calls = []

    class Persistent:
        def info(self, host, timeout=8):
            calls.append((host, timeout))
            return {"player_state": "IDLE"}

    monkeypatch.setattr(castctl, "_backend", Persistent())
    assert castctl.observe_discovered("192.168.0.160", timeout=7) == {"player_state": "IDLE"}
    assert calls == [("192.168.0.160", 7)]
