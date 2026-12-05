"""An in-place portal restart must not interrupt an active cast's media input (#4011)."""
import sys
import threading
from io import BytesIO
from types import SimpleNamespace

import pytest

import cast_portal
import growing_http
import portal_uploads
from growing_file import Cancelled


class _FakePortal:
    """Stops like ``portal.Portal.stop``: closes ``server.uploads`` when present."""

    def __init__(self, uploads):
        self.server = SimpleNamespace(uploads=uploads)

    def stop(self):
        if self.server.uploads is not None:
            self.server.uploads.close()


def _window(portal, session, *, closing=False):
    return SimpleNamespace(
        _closing=closing, _portal=portal, _portal_service=None, _entry_name=None,
        _portal_ip="10.0.0.2", _portal_qr_url="u", _portal_activity_timer=None,
        _portal_activity_period=None, session=session, now_playing=None,
        ui=SimpleNamespace(peer_links=lambda *a, **k: None))


@pytest.fixture
def early_cast(tmp_path):
    data = b"abcdef"
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", disk_usage=lambda _p: SimpleNamespace(free=10**9),
        early_cast_min_bytes=1)
    created = uploads.create("owner", "movie.mkv", len(data))
    upload = uploads._uploads[created["id"]]
    uploads.append("owner", created["id"], "bytes 0-2/6", 3, BytesIO(data[:3]))
    source = growing_http._ARRIVING[str(upload.partial_path)]
    uploads.append("owner", created["id"], "bytes 3-5/6", 3, BytesIO(data[3:]))
    yield uploads, upload, source, data
    growing_http.unregister(upload.partial_path)
    uploads.close()


def _stop(window, monkeypatch):
    monkeypatch.setitem(sys.modules, "cast_mesh", SimpleNamespace(stop=lambda w: None))
    cast_portal.PortalController(window)._stop_portal()


def test_portal_restart_keeps_active_early_cast_reader_and_session(early_cast, monkeypatch):
    uploads, _upload, source, data = early_cast
    session = object()
    window = _window(_FakePortal(uploads), session)
    _stop(window, monkeypatch)
    assert window.session is session
    assert window._portal_kept_uploads is uploads
    assert source.read(0, len(data), wait=1, stall=1) == data  # no Cancelled


def test_closing_portal_still_wakes_readers(early_cast, monkeypatch):
    uploads, _upload, source, data = early_cast
    window = _window(_FakePortal(uploads), object(), closing=True)
    _stop(window, monkeypatch)
    assert window._portal_kept_uploads is None
    with pytest.raises(Cancelled):
        source.read(0, len(data), wait=1, stall=1)


def test_kept_uploads_are_closed_when_no_portal_is_rebuilt(early_cast, monkeypatch):
    uploads, _upload, source, data = early_cast
    window = _window(_FakePortal(uploads), object())
    _stop(window, monkeypatch)
    cast_portal.PortalController(window)._close_kept_uploads()
    assert window._portal_kept_uploads is None
    with pytest.raises(Cancelled):
        source.read(0, len(data), wait=1, stall=1)
