"""#692: after a portal crash the backed-off restart brings the portal back automatically,
reusing the active cast's upload manager and leaving the cast session untouched."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cast_portal
import portal_service


class _Uploads:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class _FakePortal:
    url = "http://192.168.1.2:8123/"
    port = 8123

    def __init__(self, uploads=None, thread_alive=True):
        self.thread = SimpleNamespace(is_alive=lambda: thread_alive)
        self.server = SimpleNamespace(uploads=uploads, link_readiness_provider=None)
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1

    def attach_entry(self, entry):
        pass

    def join_url(self):
        return self.url


def test_crashed_portal_is_rebuilt_after_backoff_without_touching_cast(monkeypatch):
    now = [100.0]
    uploads = _Uploads()
    crashed = _FakePortal(uploads, thread_alive=False)
    fresh_built: list[dict] = []
    monkeypatch.setitem(sys.modules, "cast_mesh", SimpleNamespace(
        stop=lambda w: None, start=lambda w, a: None))

    def build(address, dispatch, **kw):
        fresh_built.append(kw)
        return _FakePortal(kw["uploads"])

    session = object()
    window = SimpleNamespace(
        _closing=False, _portal=crashed, _portal_ip="192.168.1.2", _portal_qr_url="u",
        _portal_service=portal_service.PortalService(lambda: crashed, log=lambda *_: None),
        _portal_restart_backoff=portal_service.RestartBackoff(clock=lambda: now[0]),
        _entry_name=None, _portal_activity_timer=None, _portal_activity_period=None,
        session=session, now_playing="/media/active.mkv", queue=["a"], cfg={},
        _portal_dispatch=lambda *a: None, _portal_apply_command=lambda *a: None,
        _device=None, _publish_portal_status=lambda: None,
        _ensure_library_indexer=lambda: None, _sync_portal_activity_timer=lambda: None,
        _save_room_checkpoint=lambda: None,
        ui=SimpleNamespace(peer_links=lambda *a, **k: None))
    window._portal_service.portal = crashed
    controller = cast_portal.PortalController(window)
    window._stop_portal = controller._stop_portal

    with patch("cast_portal.lan_interfaces.select_private_lan_ip", return_value="192.168.1.2"), \
            patch("portal.Portal", side_effect=build), \
            patch("cast_portal.entry_name.EntryName", return_value=MagicMock()), \
            patch("cast_portal.app_supervisor", create=True), \
            patch.dict(sys.modules, {"app_supervisor": MagicMock()}), \
            patch("cast_portal.save_config"):
        assert controller._refresh_portal() is True      # crash detected, retired
        assert window._portal is None and not fresh_built
        assert controller._refresh_portal() is True      # still inside the backoff
        assert window._portal is None and not fresh_built
        now[0] += 15.0                                   # backoff elapsed
        assert controller._refresh_portal() is True

    assert len(fresh_built) == 1 and fresh_built[0]["uploads"] is uploads
    assert window._portal is not None and window._portal_service.healthy()
    assert window._portal_restart_backoff.ready()
    assert window.session is session and window.now_playing == "/media/active.mkv"
    assert uploads.closed == 0
