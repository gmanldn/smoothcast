"""Exercise real loopback listeners without application dependencies."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import threading
import time

import pytest

import http_listener


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args):
        pass


@pytest.mark.parametrize("server_class", [http_listener.HTTPServer, http_listener.ThreadingHTTPServer])
def test_idle_shutdown_wakes_selector_without_extra_client(server_class, monkeypatch):
    # Without the wake the selector sleeps out its whole poll. Make that poll 30 s so the
    # regression is unmistakable and the bound below can be loose enough for a loaded host.
    monkeypatch.setattr(http_listener, "IDLE_POLL_SECONDS", 30.0)
    server = server_class(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        conn = HTTPConnection(*server.server_address, timeout=2)
        try:
            conn.request("GET", "/")
            assert conn.getresponse().status == 200
        finally:
            conn.close()
        started = time.monotonic()
        server.shutdown()
        worker.join(10)
        assert not worker.is_alive()
        assert time.monotonic() - started < 10  # a missed wake costs the 30 s poll
        assert server._wake is None
        server.shutdown()
    finally:
        server.shutdown()
        worker.join(2)
        server.server_close()


@pytest.mark.parametrize("server_class", [http_listener.HTTPServer, http_listener.ThreadingHTTPServer])
def test_stop_before_start_is_nonblocking(server_class, monkeypatch):
    monkeypatch.setattr(http_listener, "IDLE_POLL_SECONDS", 30.0)  # a missed early stop costs this
    server = server_class(("127.0.0.1", 0), Handler)
    try:
        server.shutdown()
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        worker.join(10)  # a serve loop that missed the early stop sits out the 30 s poll
        assert not worker.is_alive()
        assert server._wake is None
    finally:
        server.shutdown()
        server.server_close()
