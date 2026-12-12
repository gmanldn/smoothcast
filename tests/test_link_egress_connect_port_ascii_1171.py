"""CONNECT port must be ASCII decimal; hostile digits get a 400, never an unhandled ValueError (#1171).

The request line is decoded as latin-1, so the raw bytes 0xb2/0xb3/0xb9 (superscript digits)
satisfy str.isdigit() yet make int() raise; a 4300+ digit port trips int()'s digit limit.
"""
import socket

import pytest

import link_egress as eg
from test_link_egress import sock  # noqa: F401 - fixture reuse


def _status(path, request):
    client = socket.socket(socket.AF_UNIX)
    client.settimeout(3)
    try:
        client.connect(path)
        client.sendall(request)
        reply = b""
        while b"\r\n" not in reply:
            try:
                chunk = client.recv(1024)
            except socket.timeout:
                break
            if not chunk:
                break
            reply += chunk
        return reply.split(b"\r\n", 1)[0].decode("latin-1")
    finally:
        client.close()


@pytest.mark.parametrize("port", [b"\xb2", b"\xb3\xb9", b"44\xb2", b"9" * 5000, b"+443", b"4_43"])
def test_non_ascii_or_huge_port_is_a_400_and_never_connects(sock, port):  # noqa: F811
    calls = []
    p = eg.EgressProxy(
        sock, resolver=lambda h, prt, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", prt))],
        connector=lambda *a: calls.append(a))
    try:
        status = _status(p.path, b"CONNECT video.example:" + port + b" HTTP/1.1\r\n\r\n")
        assert "400" in status, status
        assert calls == []
    finally:
        p.close()
