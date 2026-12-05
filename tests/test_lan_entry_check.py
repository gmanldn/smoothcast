"""The install receipt requires the browser URL to reach the selected room."""
from __future__ import annotations

import ipaddress
import socket
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

import lan_entry_check

IP = "127.0.0.1"
BUILD = "2.7.0-12345678abcd"


@contextmanager
def server(reply):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, headers, body = reply(self.path, self.headers["Host"])
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer((IP, 0), Handler) as httpd:
        thread = Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield httpd.server_port
        finally:
            httpd.shutdown()
            thread.join(timeout=2)


@pytest.fixture
def local_room(monkeypatch):
    native_resolver = socket.getaddrinfo

    def resolve(host, port, *args, **kwargs):
        if host != "smoothcast.local":
            return native_resolver(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (IP, port))]

    monkeypatch.setattr(lan_entry_check.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(lan_entry_check, "PRIVATE_NETWORKS", (ipaddress.IPv4Network(IP),))


@pytest.mark.parametrize("mode, error", [
    ("redirect", None),
    ("direct", None),
    ("wrong target", "does not open the selected room"),
    ("missing page", "did not serve its browser page"),
    ("wrong build", "did not report the expected build"),
])
def test_verifies_real_http_and_rejects_wrong_room(local_room, monkeypatch, mode, error):
    def room(path, host):
        assert host == ("smoothcast.local" if mode == "direct" else f"smoothcast.local:{port}")
        if path == "/api/config":
            build = "other" if mode == "wrong build" else BUILD
            return 200, {"Content-Type": "application/json"}, f'{{"build": "{build}"}}'.encode()
        if mode == "missing page":
            return 404, {}, b""
        assert path == "/"
        return 200, {"Content-Type": "text/html"}, b""

    def entry(path, host):
        assert (path, host) == ("/", "smoothcast.local")
        target = "elsewhere.local" if mode == "wrong target" else "smoothcast.local"
        return 302, {"Location": f"http://{target}:{port}/"}, b""

    with server(room) as port, server(entry) as entry_port:
        monkeypatch.setattr(lan_entry_check, "HTTP_PORT", port if mode == "direct" else entry_port)
        if error:
            with pytest.raises(lan_entry_check.EntryCheckError, match=error):
                lan_entry_check.verify(f"http://{IP}:{port}/", BUILD)
        else:
            lan_entry_check.verify(f"http://{IP}:{port}/", BUILD)


def test_wrong_native_resolution_never_contacts_a_room(local_room, monkeypatch):
    monkeypatch.setattr(lan_entry_check.socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.2", 80)),
    ])
    with pytest.raises(lan_entry_check.EntryCheckError, match="does not resolve exclusively"):
        lan_entry_check.verify(f"http://{IP}:58959/", BUILD)


@pytest.mark.parametrize("url", [
    "https://192.168.0.1/",
    "http://192.168.0.1:0/",
    "http://user@192.168.0.1/",
    "http://8.8.8.8/",
    "http://127.0.0.1/",
])
def test_rejects_non_room_targets_before_lookup(url):
    with pytest.raises(lan_entry_check.EntryCheckError, match="private IPv4 HTTP URL"):
        lan_entry_check.verify(url, BUILD)
