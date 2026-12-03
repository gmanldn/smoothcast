"""PWA asset serving and generated icon validity (#341); no sockets."""
from __future__ import annotations

import struct
import zlib

import pytest

import portal_pwa as pwa
import pwa_manifest


class Handler:
    def __init__(self):
        self.errors, self.sent = [], []

    def _error(self, code, message):
        self.errors.append((code, message))

    def _send(self, code, body, content_type=None, extra_headers=None):
        self.sent.append((code, body, content_type, extra_headers))


def test_unknown_paths_are_not_claimed():
    h = Handler()
    for path in ("/", "/api/status", "/sw.js/", "/manifest.json", "/static/icon-64.png", ""):
        assert pwa.route(h, "GET", path) is False
    assert not h.errors and not h.sent


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "get", "HEAD"])
def test_non_get_on_public_path_is_405(method):
    h = Handler()
    assert pwa.route(h, method, "/sw.js") is True
    assert h.errors == [(405, "Method not allowed")] and not h.sent


@pytest.mark.parametrize("path", sorted(pwa_manifest.PUBLIC_PATHS))
def test_every_public_path_is_served_with_scope_header(path):
    h = Handler()
    assert pwa.route(h, "GET", path) is True
    code, body, ctype, extra = h.sent[0]
    assert code == 200 and body and ctype
    assert extra == {"Service-Worker-Allowed": "/"}


def test_content_types_match_payloads():
    types = {path: ctype for path, (_b, ctype) in pwa._files().items()}
    assert types["/manifest.webmanifest"] == "application/manifest+json"
    assert types["/sw.js"].startswith("text/javascript")
    assert types["/offline.html"].startswith("text/html")
    assert types["/static/icon-192.png"] == types["/static/icon-512.png"] == "image/png"
    assert set(types) == set(pwa_manifest.PUBLIC_PATHS)


def test_offline_page_leaks_nothing_private():
    text = pwa.OFFLINE_HTML.decode().lower()
    for word in ("pin", "session", "token", "csrf", "queue"):
        assert word not in text.replace("playback controls", "")
    assert pwa.OFFLINE_HTML.startswith(b"<!doctype html>")


def test_register_head_only_registers_over_https():
    assert 'location.protocol==="https:"' in pwa.REGISTER_HEAD
    assert "isSecureContext" in pwa.REGISTER_HEAD
    assert 'href="/manifest.webmanifest"' in pwa.REGISTER_HEAD


def _decode(png: bytes):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos:pos + 4])
        kind, data = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", png[pos + 8 + length:pos + 12 + length])
        assert crc == zlib.crc32(kind + data) & 0xFFFFFFFF
        chunks[kind] = data
        pos += 12 + length
    return chunks


@pytest.mark.parametrize("size", [16, 48])
def test_icon_png_is_valid_deterministic_and_has_play_triangle(size):
    png = pwa.icon_png(size)
    assert pwa.icon_png(size) is png  # cached
    chunks = _decode(png)
    w, h, depth, color, *_ = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    assert (w, h, depth, color) == (size, size, 8, 2)
    raw = zlib.decompress(chunks[b"IDAT"])
    stride = 1 + 3 * size
    assert len(raw) == stride * size
    rows = [raw[i * stride:(i + 1) * stride] for i in range(size)]
    assert all(r[0] == 0 for r in rows)
    pixels = {tuple(r[1 + 3 * x:4 + 3 * x]) for r in rows for x in range(size)}
    assert pixels == {(16, 20, 24), (238, 242, 246)}
    centre = rows[size // 2]
    assert tuple(centre[1 + 3 * (size // 2):4 + 3 * (size // 2)]) == (238, 242, 246)
    assert tuple(rows[0][1:4]) == (16, 20, 24)  # corners stay background
