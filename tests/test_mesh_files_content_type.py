"""Focused regression for peer active-content-type isolation (#15).

The fix keeps peer-supplied media labels away from active document MIME types on
the portal origin and attaches a restrictive response policy. Isolated: a tiny
loopback peer, no GUI and no real receiver.
"""
from __future__ import annotations

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_files
from test_room_conformance import RoomHarness

DATA = b"mesh-media-bytes" * 64
KEY = "qh:" + "a" * 32


def get(harness, path):
    port = harness.server.server_address[1]
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
    reply = conn.getresponse()
    return reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read()


class Peer(BaseHTTPRequestHandler):
    """A peer that serves bytes with an attacker-chosen Content-Type."""

    protocol_version = "HTTP/1.1"
    content_type = "video/x-matroska"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(DATA)))
        self.send_header("Content-Type", Peer.content_type)
        self.end_headers()
        self.wfile.write(DATA)


def serve_peer():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def proxy_of(server):
    proxy = RoomHarness(count=1)
    proxy.server.mesh_files = mesh_files.MeshFiles(
        lambda _k: None, lambda _k: ["peer"],
        lambda _o: f"http://127.0.0.1:{server.server_address[1]}/")
    return proxy


# -- the sanitiser keeps only genuine audio/video labels ----------------------

@pytest.mark.parametrize("value,expected", [
    ("video/x-matroska", "video/x-matroska"),
    ("audio/mpeg", "audio/mpeg"),
    ("video/mp4; codecs=avc1", "video/mp4"),
    ("  Video/MP4  ", "video/mp4"),
    ("video/vnd.dlna.mpeg-tts", "video/vnd.dlna.mpeg-tts"),
    ("audio/x-flac", "audio/x-flac"),
])
def test_safe_content_type_keeps_media_labels(value, expected):
    assert mesh_files._safe_peer_content_type(value) == expected


@pytest.mark.parametrize("value", [
    "text/html", "application/xhtml+xml", "application/javascript",
    "image/svg+xml", "text/plain", "multipart/byteranges",
    "video/mp4<script>", "video/", "video", "", "not-a-type", None,
])
def test_safe_content_type_rejects_active_or_malformed_labels(value):
    assert mesh_files._safe_peer_content_type(value) == "application/octet-stream"


# -- the proxy never exposes a peer's active document type --------------------

@pytest.mark.parametrize("hostile", [
    "text/html", "application/xhtml+xml", "image/svg+xml", "application/javascript",
])
def test_proxy_downgrades_hostile_peer_content_types(hostile):
    Peer.content_type = hostile
    server = serve_peer()
    proxy = proxy_of(server)
    try:
        status, headers, body = get(proxy, f"/mesh/file/{KEY}")
        assert status == 200 and body == DATA
        assert headers["content-type"] == "application/octet-stream"
        assert headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert headers["accept-ranges"] == "bytes"
    finally:
        proxy.close()
        server.shutdown()
        server.server_close()


def test_proxy_forwards_a_genuine_media_type_and_policy():
    Peer.content_type = "video/mp4"
    server = serve_peer()
    proxy = proxy_of(server)
    try:
        status, headers, body = get(proxy, f"/mesh/file/{KEY}")
        assert status == 200 and body == DATA
        assert headers["content-type"] == "video/mp4"
        assert headers["content-security-policy"] == "default-src 'none'; sandbox"
    finally:
        proxy.close()
        server.shutdown()
        server.server_close()


# -- a peer's generation label is copied into our response, so it is validated --

class GenerationPeer(Peer):
    generation = ""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(DATA)))
        self.send_header("Content-Type", "video/mp4")
        self.send_header("X-SmoothCast-Generation", GenerationPeer.generation)
        self.end_headers()
        self.wfile.write(DATA)


def _through_proxy(generation):
    GenerationPeer.generation = generation
    server = ThreadingHTTPServer(("127.0.0.1", 0), GenerationPeer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    proxy = proxy_of(server)
    try:
        port = proxy.server.server_address[1]
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", f"/mesh/file/{KEY}", headers={"Host": f"127.0.0.1:{port}"})
        reply = conn.getresponse()
        reply.read()
        return reply.status, {k.lower(): v for k, v in reply.getheaders()}
    finally:
        proxy.close()
        server.shutdown()
        server.server_close()


def test_a_real_generation_label_is_forwarded():
    label = "a" * 64
    status, headers = _through_proxy(label)
    assert status == 200 and headers["x-smoothcast-generation"] == label


@pytest.mark.parametrize("hostile", [
    "abc\r\n X-Evil: 1", "a b", "a" * 129, "caf\xe9", "<script>",
])
def test_a_hostile_generation_label_is_never_echoed_to_the_viewer(hostile):
    status, headers = _through_proxy(hostile)
    assert status != 200
    assert "x-evil" not in headers
    assert hostile not in headers.values()
