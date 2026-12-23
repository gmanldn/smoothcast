"""Portal serves the installable-remote shell without exposing private state (#341)."""
from __future__ import annotations

import json
import struct
import zlib

import pytest

import portal_pwa
import pwa_manifest
from test_portal import PortalRig


@pytest.fixture()
def rig():
    r = PortalRig()
    yield r
    r.server.shutdown()
    r.server.server_close()


def test_shell_files_are_public_and_typed(rig):
    for path, kind in (("/manifest.webmanifest", "application/manifest+json"), ("/sw.js", "text/javascript"),
                       ("/offline.html", "text/html"), ("/static/icon-192.png", "image/png"),
                       ("/static/icon-512.png", "image/png")):
        status, body, headers = rig.request("GET", path)
        assert status == 200, path
        assert headers["Content-Type"].startswith(kind) and headers["X-Content-Type-Options"] == "nosniff"
    manifest = json.loads(rig.request("GET", "/manifest.webmanifest")[1])
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/"


def test_every_shell_asset_exists_so_service_worker_install_cannot_fail(rig):
    for path in pwa_manifest.SHELL_ASSETS:
        assert rig.request("GET", path)[0] == 200, path


def test_icons_are_valid_pngs_of_declared_size():
    for size in (192, 512):
        png = portal_pwa.icon_png(size)
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", png[16:24])
        assert (width, height) == (size, size)
        idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
        assert len(zlib.decompress(idat)) == size * (size * 3 + 1)


def test_shell_responses_carry_no_room_or_session_data(rig):
    name = rig.server.room.name
    for path in pwa_manifest.PUBLIC_PATHS:
        status, body, headers = rig.request("GET", path)
        assert name.encode() not in body and "Set-Cookie" not in headers, path


def test_non_get_is_refused_and_private_paths_stay_gated(rig):
    assert rig.request("POST", "/sw.js", {})[0] in (403, 405)
    assert rig.request("GET", "/api/status")[0] in (401, 403)
    assert rig.request("GET", "/sw.js?x=1")[0] == 200   # query ignored by routing; worker itself skips queried URLs


def test_page_links_manifest_registers_only_over_https_and_csp_allows_worker(rig):
    status, body, headers = rig.request("GET", "/")
    html = body.decode()
    assert '<link rel="manifest" href="/manifest.webmanifest">' in html
    assert 'location.protocol==="https:"' in html and "isSecureContext" in html
    assert "worker-src 'self'" in headers["Content-Security-Policy"]


def test_service_worker_never_references_private_routes_and_falls_back_offline():
    js = pwa_manifest.service_worker()
    for private in ("/api/", "/queue", "/history", "/media", "/pair"):
        assert private not in js
    assert "/offline.html" in js and "navigate" in js


def test_worker_registers_over_https_or_this_computers_loopback_only():
    """The headless daemon page is http://127.0.0.1 (a secure context): installable there, never on a LAN IP."""
    head = portal_pwa.REGISTER_HEAD
    assert 'location.protocol==="https:"' in head and "isSecureContext" in head
    assert '["localhost","127.0.0.1","[::1]"].indexOf(location.hostname)>=0' in head
    assert "192.168" not in head and "0.0.0.0" not in head


def test_install_button_script_is_inline_and_never_carries_room_data(rig):
    status, body, headers = rig.request("GET", "/")
    html = body.decode()
    assert "beforeinstallprompt" in html and 'id="installApp"' in html.replace("r.id=\"installApp\"", 'id="installApp"')
    assert "script-src 'unsafe-inline'" in headers["Content-Security-Policy"]
    # Whole words: the standard "appinstalled" event name contains the letters "pin" (#3457).
    import re
    for secret in ("pin", "token", "session"):
        assert not re.search(rf"\b{secret}\b", portal_pwa.INSTALL_SCRIPT.lower()), secret
