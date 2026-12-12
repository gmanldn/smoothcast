"""#692: a crashed portal is stopped and backed off without touching the active cast."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import patch

import cast_portal
import portal_service


class _Uploads:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class _CrashedPortal:
    """Server thread died and stop() itself raises, as a wedged/crashed portal may."""

    def __init__(self, uploads):
        self.thread = SimpleNamespace(is_alive=lambda: False)
        self.server = SimpleNamespace(uploads=uploads)
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1
        raise RuntimeError("portal crashed")


def test_crashed_portal_restart_leaves_active_cast_and_its_uploads_alone(monkeypatch):
    monkeypatch.setitem(sys.modules, "cast_mesh", SimpleNamespace(stop=lambda w: None))
    uploads = _Uploads()
    portal = _CrashedPortal(uploads)
    session = object()
    window = SimpleNamespace(
        _closing=False, _portal=portal, _portal_ip="192.168.1.2", _portal_qr_url="u",
        _portal_service=portal_service.PortalService(lambda: portal, log=lambda *_: None),
        _portal_restart_backoff=portal_service.RestartBackoff(clock=lambda: 100.0),
        _entry_name=None, _portal_activity_timer=None, _portal_activity_period=None,
        session=session, now_playing="/media/active.mkv", queue=["a", "b"],
        ui=SimpleNamespace(peer_links=lambda *a, **k: None))
    window._portal_service.portal = portal  # as started by the controller
    controller = cast_portal.PortalController(window)
    window._stop_portal = controller._stop_portal
    assert not window._portal_service.healthy()

    with patch("cast_portal.lan_interfaces.select_private_lan_ip", return_value="192.168.1.2"):
        assert controller._refresh_portal() is True

    assert portal.stop_calls == 1                      # the crashed portal was retired
    assert window._portal is None and window._portal_service is None
    assert window.session is session                  # active cast untouched
    assert window.now_playing == "/media/active.mkv" and window.queue == ["a", "b"]
    assert window._portal_kept_uploads is uploads     # cast's growing-file reader survives
    assert uploads.closed == 0
    assert not window._portal_restart_backoff.ready() # restart is backed off, not hot-looped
