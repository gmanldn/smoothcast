"""Focused regression for bounded portal connection admission (#14).

The fix admits accepted sockets through a ``BoundedSemaphore`` before any request
worker starts, closes over-capacity connections promptly, and always returns a
permit - including when worker creation fails. Isolated: no real sockets, no GUI.
"""
from __future__ import annotations

from pathlib import Path
import socketserver
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal


class FakeSocket:
    """Just enough socket for ``BaseServer.shutdown_request`` to close."""

    def __init__(self):
        self.shutdown_called = False
        self.closed = False

    def shutdown(self, how):
        self.shutdown_called = True

    def close(self):
        self.closed = True


def server_with(slots):
    server = portal._PortalHTTPServer.__new__(portal._PortalHTTPServer)
    server._connection_slots = threading.BoundedSemaphore(slots)
    return server


def stub_base(monkeypatch, name, sink):
    monkeypatch.setattr(socketserver.ThreadingMixIn, name, sink)


def test_server_declares_a_bounded_backlog_and_bounded_shutdown():
    assert portal._PortalHTTPServer.request_queue_size == portal.MAX_HTTP_CONNECTIONS
    assert portal._PortalHTTPServer.daemon_threads is True
    assert portal._PortalHTTPServer.block_on_close is False


def test_admission_is_bounded_before_workers_start(monkeypatch):
    handled = []
    stub_base(monkeypatch, "process_request",
              lambda self, request, address: handled.append(address))
    server = server_with(2)
    first, second, third = FakeSocket(), FakeSocket(), FakeSocket()
    server.process_request(first, ("192.168.1.10", 1))
    server.process_request(second, ("192.168.1.11", 2))
    server.process_request(third, ("192.168.1.12", 3))
    assert handled == [("192.168.1.10", 1), ("192.168.1.11", 2)]
    # The over-capacity socket is refused promptly, never queued to a worker.
    assert third.shutdown_called and third.closed
    assert not first.closed and not second.closed


def test_a_finished_worker_returns_capacity(monkeypatch):
    stub_base(monkeypatch, "process_request", lambda self, request, address: None)
    stub_base(monkeypatch, "process_request_thread", lambda self, request, address: None)
    server = server_with(1)
    held, refused = FakeSocket(), FakeSocket()
    server.process_request(held, ("a", 1))
    server.process_request(refused, ("b", 2))
    assert refused.closed and not held.closed
    server.process_request_thread(held, ("a", 1))   # the worker finishes
    admitted = FakeSocket()
    server.process_request(admitted, ("c", 3))       # capacity came back
    assert not admitted.closed


def test_capacity_is_returned_when_worker_creation_fails(monkeypatch):
    def boom(self, request, address):
        raise RuntimeError("cannot start worker")
    stub_base(monkeypatch, "process_request", boom)
    server = server_with(1)
    with pytest.raises(RuntimeError):
        server.process_request(FakeSocket(), ("a", 1))
    stub_base(monkeypatch, "process_request", lambda self, request, address: None)
    retry = FakeSocket()
    server.process_request(retry, ("b", 2))
    assert not retry.closed
