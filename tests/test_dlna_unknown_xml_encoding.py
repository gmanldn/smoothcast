"""A renderer reply naming an unknown XML encoding is invalid XML, not a crash (#6008)."""
from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import dlna  # noqa: E402

BAD = b"<?xml version='1.0' encoding='bogus-charset'?><root/>"


def _renderer(port: int) -> dlna.Renderer:
    return dlna.Renderer(
        name="Fake", host="127.0.0.1", location=f"http://127.0.0.1:{port}/d",
        transport_url=f"http://127.0.0.1:{port}/t",
        transport_service="urn:schemas-upnp-org:service:AVTransport:1")


def _serve(status: int, body: bytes):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run() -> None:
        conn, _ = srv.accept()
        conn.recv(65536)
        head = (f"HTTP/1.1 {status} X\r\nContent-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n").encode()
        conn.sendall(head + body)
        conn.close()
        srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]


@pytest.fixture(autouse=True)
def _loopback(monkeypatch):
    from urllib.parse import urlsplit

    def url(value, expected_host=None):
        parts = urlsplit(value)
        return parts.hostname, parts.port, parts.path or "/"

    monkeypatch.setattr(dlna, "_url", url)


@pytest.mark.parametrize("status", [200, 500])
def test_control_reply_with_unknown_encoding_is_a_dlna_error(status):
    port = _serve(status, BAD)
    with pytest.raises(dlna.DlnaError):
        dlna._soap(_renderer(port), "Play", {"InstanceID": "0", "Speed": "1"})


def test_description_with_unknown_encoding_is_invalid_receiver_xml():
    with pytest.raises(dlna.DlnaError):
        dlna.parse_renderer(BAD, "http://127.0.0.1:1/d", "127.0.0.1")


def test_track_metadata_with_unknown_encoding_keeps_the_poll(monkeypatch):
    envelope = ("<r><TrackMetaData>" + BAD.decode().replace("<", "&lt;").replace(">", "&gt;")
                + "</TrackMetaData><RelTime>0:00:05</RelTime></r>")
    import xml.etree.ElementTree as ET
    root = ET.fromstring(envelope)

    def soap(_renderer, action, _params, **_kw):
        if action == "GetPositionInfo":
            return root
        return ET.fromstring("<r><CurrentTransportState>PLAYING</CurrentTransportState></r>")

    monkeypatch.setattr(dlna, "_soap", soap)
    result = dlna.info(_renderer(1))
    assert result is not None
