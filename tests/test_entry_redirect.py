"""Portless entry is a bounded, fixed LAN redirect, not an HTTP proxy."""
import ipaddress
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import entry_redirect


def request(host="smoothcast.local", target="/", method="GET"):
    return f"{method} {target} HTTP/1.1\r\nHost: {host}".encode("ascii")


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_root_redirect_uses_fixed_port(method):
    result = entry_redirect.response(request(method=method), "192.168.1.9",
                                     "smoothcast.local", 58959)
    assert result.startswith(b"HTTP/1.1 302")
    assert b"Location: http://smoothcast.local:58959/\r\n" in result
    assert b"Cache-Control: no-store" in result


@pytest.mark.parametrize("header,peer", [
    (request(host="evil.local"), "192.168.1.9"),
    (request(host="smoothcast.local:123"), "192.168.1.9"),
    (request(target="//evil.local"), "192.168.1.9"),
    (request(method="POST"), "192.168.1.9"),
    (request() + b"\r\nHost: smoothcast.local", "192.168.1.9"),
    (request(), "8.8.8.8"),
])
def test_untrusted_requests_never_redirect(header, peer):
    result = entry_redirect.response(header, peer, "smoothcast.local", 58959)
    assert b"Location:" not in result and b"302" not in result


def test_wildcard_and_public_interface_are_never_bound():
    assert entry_redirect.start("0.0.0.0", "smoothcast.local", 58959) is None
    assert entry_redirect.start("8.8.8.8", "smoothcast.local", 58959) is None


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses exclusive socket binding")
def test_redirect_rebinds_after_serving_a_connection(monkeypatch):
    address = "127.0.0.1"
    monkeypatch.setattr(entry_redirect, "LAN_NETS", (ipaddress.ip_network(address),))
    monkeypatch.setattr(entry_redirect, "ENTRY_PORT", 0)
    redirect = entry_redirect.start(address, "smoothcast.local", 58959)
    assert redirect is not None
    try:
        port = redirect.listener.getsockname()[1]
        monkeypatch.setattr(entry_redirect, "ENTRY_PORT", port)
        assert entry_redirect.start(address, "smoothcast.local", 58960) is None
        with socket.create_connection((address, port), timeout=2) as client:
            client.sendall(request() + b"\r\n\r\n")
            with client.makefile("rb") as reply:
                assert b"Location: http://smoothcast.local:58959/\r\n" in reply.read()
    finally:
        redirect.close()

    replacement = entry_redirect.start(address, "smoothcast.local", 58960)
    assert replacement is not None
    replacement.close()


def _denied(monkeypatch, errno_value, logged):
    import errno
    real = socket.socket

    class Denied(real):
        def bind(self, addr):
            raise OSError(getattr(errno, errno_value), "refused")

    monkeypatch.setattr(entry_redirect.socket, "socket", Denied)
    monkeypatch.setattr(entry_redirect, "LAN_NETS", (ipaddress.ip_network("127.0.0.1"),))
    monkeypatch.setattr(entry_redirect.error_log, "log", lambda m, **k: logged.append((m, k["code"])))
    monkeypatch.setattr(entry_redirect, "_REPORTED", set())


def test_unprivileged_bind_without_helper_reports_needs_setup_once(monkeypatch):
    import lan80_provider
    logged = []
    _denied(monkeypatch, "EACCES", logged)
    monkeypatch.setattr(lan80_provider, "bind_private_port80", lambda ip: None)
    monkeypatch.setattr(lan80_provider, "trusted_helper", lambda p: False)
    assert entry_redirect.start("127.0.0.1", "smoothcast.local", 8080) is None
    assert entry_redirect.start("127.0.0.1", "smoothcast.local", 8080) is None
    assert entry_redirect.LAST_FAILURE["reason"] == "needs_setup"
    assert [code for _, code in logged] == ["entry.port80.needs_setup"]
    assert "numeric room URL" in logged[0][0]


def test_failing_installed_helper_is_distinguished(monkeypatch):
    import lan80_provider
    logged = []
    _denied(monkeypatch, "EPERM", logged)
    monkeypatch.setattr(lan80_provider, "bind_private_port80", lambda ip: None)
    monkeypatch.setattr(lan80_provider, "trusted_helper", lambda p: True)
    assert entry_redirect.start("127.0.0.1", "smoothcast.local", 8080) is None
    assert entry_redirect.LAST_FAILURE["reason"] == "helper_failed"


def test_collision_is_reported_and_never_uses_the_helper(monkeypatch):
    import lan80_provider
    logged = []
    _denied(monkeypatch, "EADDRINUSE", logged)
    monkeypatch.setattr(lan80_provider, "bind_private_port80",
                        lambda ip: pytest.fail("helper must not service a collision"))
    assert entry_redirect.start("127.0.0.1", "smoothcast.local", 8080) is None
    assert entry_redirect.LAST_FAILURE["reason"] == "in_use"
