"""A refused POST closes cleanly: unread body bytes never become a connection reset (#7202)."""
from __future__ import annotations

import socket

from portal import _Handler


def test_settle_unread_request_swallows_queued_bytes_and_sends_fin():
    server_side, client_side = socket.socketpair()
    try:
        client_side.sendall(b"x" * 20000)  # a request body the handler never read
        handler = _Handler.__new__(_Handler)
        handler.connection = server_side
        handler.wfile = server_side.makefile("wb")
        handler._settle_unread_request()
        client_side.settimeout(2)
        assert client_side.recv(1) == b""  # FIN seen, not a reset
        assert server_side.fileno() != -1
    finally:
        server_side.close()
        client_side.close()


def test_settle_unread_request_is_bounded_and_tolerates_a_dead_socket():
    server_side, client_side = socket.socketpair()
    handler = _Handler.__new__(_Handler)
    handler.connection = server_side
    handler.wfile = server_side.makefile("wb")
    client_side.sendall(b"y" * 200000)
    handler._settle_unread_request(limit=8192)  # returns without draining everything
    server_side.close()
    client_side.close()
    handler._settle_unread_request()  # closed socket: no exception
