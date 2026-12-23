"""Idle HTTP listeners barely wake, yet stopping one stays prompt (#5609)."""
from __future__ import annotations

import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import http_listener  # noqa: E402


class _Counting(socketserver._ServerSelector):  # type: ignore[misc,name-defined]
    calls = 0

    def select(self, timeout=None):
        type(self).calls += 1
        return super().select(timeout)


@pytest.fixture
def counting(monkeypatch):
    _Counting.calls = 0
    monkeypatch.setattr(socketserver, "_ServerSelector", _Counting)
    return _Counting


def _serve(server_class, bind="127.0.0.1", interval=0.1):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def handle(self):
            hits.append(1)

    server = server_class((bind, 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=interval), daemon=True)
    thread.start()
    return server, thread, hits


@pytest.mark.parametrize("server_class", [http_listener.ThreadingHTTPServer, http_listener.HTTPServer])
def test_idle_listener_wakes_rarely_even_when_asked_for_a_short_poll(counting, server_class):
    server, thread, _hits = _serve(server_class)
    try:
        time.sleep(0.2)
        counting.calls = 0
        time.sleep(1.5)
        # 0.1 s polling would be ~15 wakeups here.
        assert counting.calls <= 2, counting.calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize("bind", ["127.0.0.1", "0.0.0.0"])
def test_shutdown_is_prompt_and_serves_no_phantom_request(counting, bind, monkeypatch):
    monkeypatch.setattr(http_listener, "IDLE_POLL_SECONDS", 30.0)
    server, thread, hits = _serve(http_listener.ThreadingHTTPServer, bind)
    time.sleep(0.2)
    started = time.monotonic()
    server.shutdown()
    elapsed = time.monotonic() - started
    server.server_close()
    thread.join(2)
    assert elapsed < 10.0, elapsed  # a missed wake costs the 30 s idle poll
    assert not thread.is_alive()
    assert hits == []


def test_real_requests_are_still_served(counting):
    import urllib.request
    served = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            served.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http_listener.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.1), daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        assert urllib.request.urlopen(f"http://127.0.0.1:{port}/x", timeout=2).read() == b"ok"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
    assert served == ["/x"]


def _other_ipv4():
    import socket
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        ip = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    return None if ip.startswith("127.") or ip == "0.0.0.0" else ip


def test_shutdown_is_prompt_on_a_non_loopback_bind(counting, monkeypatch):
    monkeypatch.setattr(http_listener, "IDLE_POLL_SECONDS", 30.0)
    ip = _other_ipv4()
    if ip is None:
        pytest.skip("no non-loopback IPv4 address")
    server, thread, hits = _serve(http_listener.ThreadingHTTPServer, ip)
    time.sleep(0.2)
    started = time.monotonic()
    server.shutdown()
    assert time.monotonic() - started < 10.0  # a missed wake costs the 30 s idle poll
    server.server_close()
    thread.join(2)
    assert hits == []


@pytest.mark.parametrize("bind", ["::1", "::"])
def test_shutdown_is_prompt_on_an_ipv6_bind(counting, bind, monkeypatch):
    monkeypatch.setattr(http_listener, "IDLE_POLL_SECONDS", 30.0)
    import socket

    class V6(http_listener.ThreadingHTTPServer):
        address_family = socket.AF_INET6

    try:
        server, thread, hits = _serve(V6, bind)
    except OSError:
        pytest.skip("IPv6 unavailable")
    time.sleep(0.2)
    started = time.monotonic()
    server.shutdown()
    assert time.monotonic() - started < 10.0  # a missed wake costs the 30 s idle poll
    server.server_close()
    thread.join(2)
    assert hits == []


def test_failed_wake_connect_falls_back_to_the_poll_and_never_hangs(counting, monkeypatch):
    monkeypatch.setattr(http_listener, "IDLE_POLL_SECONDS", 0.3)

    def refuse(*args, **kwargs):
        raise OSError("refused")

    monkeypatch.setattr(http_listener.socket, "create_connection", refuse)
    server, thread, _hits = _serve(http_listener.ThreadingHTTPServer)
    time.sleep(0.2)
    started = time.monotonic()
    server.shutdown()
    assert time.monotonic() - started < 2.0
    server.server_close()
    thread.join(2)
    assert not thread.is_alive()


def test_shutdown_twice_and_shutdown_racing_the_loop_start_are_harmless(counting):
    server, thread, _hits = _serve(http_listener.ThreadingHTTPServer)
    time.sleep(0.2)
    server.shutdown()
    thread.join(2)
    started = time.monotonic()
    server.shutdown()  # the loop is gone: returns at once
    assert time.monotonic() - started < 0.5
    server.server_close()

    late = http_listener.ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    stopper = threading.Thread(target=late.shutdown, daemon=True)
    stopper.start()                      # asked to stop before serving begins
    time.sleep(0.05)
    loop = threading.Thread(target=late.serve_forever, daemon=True)
    loop.start()
    stopper.join(3)
    loop.join(3)
    late.server_close()
    assert not stopper.is_alive() and not loop.is_alive()


def test_wake_connect_leaves_admission_accounting_and_stderr_clean(counting, capfd):
    import mesh_http
    server = mesh_http._Server(("127.0.0.1", 0), BaseHTTPRequestHandler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.1), daemon=True)
    thread.start()
    time.sleep(0.2)
    server.shutdown()
    server.server_close()
    thread.join(2)
    assert server._source_open == {}
    assert capfd.readouterr().err == ""
