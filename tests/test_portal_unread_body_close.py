"""A refused POST closes cleanly: unread body bytes never become a connection reset (#7202)."""
from __future__ import annotations

import socket

from portal import _Handler


def _queue_unread(sock, payload):
    """Queue as much of payload as the kernel buffer takes, never blocking.

    macOS socketpair buffers are ~8 KB, so a blocking sendall of a bigger body waits for a reader
    that is the code under test and hangs the worker."""
    sock.setblocking(False)
    sent = 0
    try:
        while sent < len(payload):
            sent += sock.send(payload[sent:])
    except BlockingIOError:
        pass
    sock.setblocking(True)
    return sent


def test_settle_unread_request_swallows_queued_bytes_and_sends_fin():
    server_side, client_side = socket.socketpair()
    try:
        assert _queue_unread(client_side, b"x" * 20000) > 0  # a request body the handler never read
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
    assert _queue_unread(client_side, b"y" * 200000) > 0
    handler._settle_unread_request(limit=8192)  # returns without draining everything
    server_side.close()
    client_side.close()
    handler._settle_unread_request()  # closed socket: no exception
