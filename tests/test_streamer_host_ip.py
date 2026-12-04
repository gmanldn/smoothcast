"""streamer.host_ip: a loopback receiver must be given a loopback media host (#3225).

The headless e2e fake receiver refuses media URLs that do not resolve exclusively
to loopback, so advertising this machine's LAN address to it can never work.
Real LAN receivers keep the route/enumeration path.
"""
from __future__ import annotations

import streamer


def test_loopback_receiver_gets_loopback_media_host():
    assert streamer.host_ip("127.0.0.1") == "127.0.0.1"
    assert streamer.host_ip("127.8.9.10") == "127.0.0.1"


def test_non_loopback_receiver_still_uses_the_route(monkeypatch):
    class FakeSock:
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def connect(self, addr):
            assert addr == ("192.168.1.50", 8009)
        def getsockname(self):
            return ("192.168.1.7", 5555)

    monkeypatch.setattr(streamer.socket, "socket", lambda *a, **k: FakeSock())
    assert streamer.host_ip("192.168.1.50") == "192.168.1.7"


def test_invalid_or_missing_receiver_is_not_treated_as_loopback(monkeypatch):
    monkeypatch.setattr(streamer.lan_interfaces, "select_private_lan_ip",
                        lambda device_host=None: "192.168.1.7")
    for bad in (None, "", "not-an-ip", "::1x", "128.0.0.1"):
        assert streamer.host_ip(bad) == "192.168.1.7"
