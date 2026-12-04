"""Serve the installable-remote shell: manifest, service worker, icons, offline page (#341).

Public and read-only. Nothing here carries a room name, PIN, session, queue or
status; the offline page is a static notice. The page registers the worker only
in a secure HTTPS context, so plain-HTTP LAN browsers keep working unchanged.
"""
from __future__ import annotations

import json
import struct
import zlib
from functools import lru_cache

import pwa_manifest

# Registered over HTTPS or on this computer's own loopback address (a secure context, so the
# headless daemon's http://127.0.0.1 page is installable); plain-HTTP LAN pages never register.
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
INSTALL_SCRIPT = (
    '(function(){var ev=null,ios=/iPad|iPhone|iPod/.test(navigator.userAgent),'
    'app=matchMedia("(display-mode: standalone)").matches||navigator.standalone===true;'
    'function row(){var r=document.getElementById("installApp");if(r)return r;'
    'var at=document.querySelector(".home-actions");if(!at||app)return null;'
    'r=document.createElement("p");r.id="installApp";r.className="install-app";r.hidden=true;'
    'var t=document.createElement("span"),b=document.createElement("button");t.id="installAppText";b.id="installAppButton";'
    'b.type="button";b.className="secondary";b.textContent="Install SmoothCast app";b.hidden=true;'
    'b.addEventListener("click",function(){var e=ev;if(!e)return;ev=null;b.disabled=true;'
    'try{e.prompt();Promise.resolve(e.userChoice).then(function(c){if(c&&c.outcome==="accepted")r.hidden=true;b.disabled=false},'
    'function(){b.disabled=false})}catch(_){b.disabled=false}});'
    'r.append(t,b);at.after(r);return r}'
    'function show(){var r=row();if(!r)return;var b=r.querySelector("button"),t=r.querySelector("span");'
    'b.hidden=!ev;t.textContent=ev?"Open SmoothCast like an app, one tap from your home screen or desktop. ":'
    '(ios?"On iPhone or iPad, choose Share, then Add to Home Screen to keep SmoothCast on your home screen.":"");'
    'r.hidden=!ev&&!ios}'
    'addEventListener("beforeinstallprompt",function(e){e.preventDefault();ev=e;show()});'
    'addEventListener("appinstalled",function(){ev=null;var r=document.getElementById("installApp");if(r)r.hidden=true});'
    'addEventListener("DOMContentLoaded",show)})();')
REGISTER_HEAD = ('<link rel="manifest" href="/manifest.webmanifest">'
                 '<script>if("serviceWorker"in navigator&&window.isSecureContext&&(location.protocol==="https:"||'
                 + json.dumps(list(LOOPBACK_HOSTS)).replace(" ", "") + '.indexOf(location.hostname)>=0))'
                 'addEventListener("load",function(){navigator.serviceWorker.register("/sw.js",{scope:"/"}).catch(function(){})});'
                 + INSTALL_SCRIPT + '</script>')

OFFLINE_HTML = (b'<!doctype html><html lang="en"><head><meta charset="utf-8">'
                b'<meta name="viewport" content="width=device-width,initial-scale=1"><title>SmoothCast offline</title></head>'
                b'<body style="font:16px system-ui,sans-serif;background:#101418;color:#eee;padding:24px">'
                b'<h1>SmoothCast is not reachable</h1><p>Check that this phone is on the same Wi-Fi as the computer, '
                b'then reload. Playback controls and room status are not available offline.</p></body></html>')


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


@lru_cache(maxsize=4)
def icon_png(size: int) -> bytes:
    """A solid dark square with a light play triangle; deterministic, no assets."""
    bg, fg = (16, 20, 24), (238, 242, 246)
    rows = bytearray()
    left, right, mid = size * 0.36, size * 0.70, size / 2
    for y in range(size):
        rows.append(0)
        half = (y - mid) / (size * 0.20)         # triangle half-height fraction
        for x in range(size):
            inside = abs(half) <= 1 and left <= x <= left + (right - left) * (1 - abs(half))
            rows.extend(fg if inside else bg)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + _chunk(b"IEND", b""))


def _files() -> dict[str, tuple[bytes, str]]:
    return {
        "/manifest.webmanifest": (pwa_manifest.manifest().encode(), "application/manifest+json"),
        "/sw.js": (pwa_manifest.service_worker().encode(), "text/javascript; charset=utf-8"),
        "/offline.html": (OFFLINE_HTML, "text/html; charset=utf-8"),
        "/static/icon-192.png": (icon_png(192), "image/png"),
        "/static/icon-512.png": (icon_png(512), "image/png"),
    }


def route(handler, method: str, path: str) -> bool:
    if path not in pwa_manifest.PUBLIC_PATHS:
        return False
    if method != "GET":
        handler._error(405, "Method not allowed")
        return True
    body, content_type = _files()[path]
    handler._send(200, body, content_type=content_type, extra_headers={"Service-Worker-Allowed": "/"})
    return True
