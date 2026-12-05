"""Automatic node-port allocation and prebound socket adoption (#3858)."""
import errno
import socket
from types import SimpleNamespace


import lan80_provider
import portal


def test_default_allocation_skips_occupied_ports(monkeypatch):
    attempts = []

    def server(address, *args, **kwargs):
        attempts.append(address[1])
        if address[1] < 668:
            raise OSError(errno.EADDRINUSE, "occupied")
        return SimpleNamespace(server_address=address)

    monkeypatch.setattr(portal, "_PortalHTTPServer", server)
    room, fallback = portal.bind_room_server(("192.168.1.9", 666), "123456", None)
    assert attempts == [666, 667, 668]
    assert room.server_address[1] == 668 and fallback


def test_low_port_permission_denial_uses_prebound_listener(monkeypatch):
    listener = object()
    attempts, requested = [], []

    def server(address, *args, **kwargs):
        attempts.append((address[1], kwargs.get("listener")))
        if "listener" not in kwargs:
            raise PermissionError(errno.EACCES, "privileged")
        return SimpleNamespace(server_address=address)

    monkeypatch.setattr(portal, "_PortalHTTPServer", server)
    monkeypatch.setattr(lan80_provider, "node_helper_available", lambda _: True)
    monkeypatch.setattr(lan80_provider, "bind_private_port",
                        lambda ip, port, **kw: requested.append((ip, port)) or listener)
    room, fallback = portal.bind_room_server(("192.168.1.9", 666), "123456", None)
    assert attempts == [(666, None), (666, listener)]
    assert requested == [("192.168.1.9", 666)]
    assert room.server_address[1] == 666 and not fallback


def test_privileged_range_unavailable_reports_safe_fallback(monkeypatch):
    attempts, errors = [], []

    def server(address, *args, **kwargs):
        attempts.append(address[1])
        if address[1] < 1024:
            raise PermissionError(errno.EACCES, "privileged")
        return SimpleNamespace(server_address=address)

    monkeypatch.setattr(portal, "_PortalHTTPServer", server)
    monkeypatch.setattr(lan80_provider, "node_helper_available", lambda _: False)
    def unexpected(*a, **kw):
        raise AssertionError("missing helper must not be invoked")
    monkeypatch.setattr(lan80_provider, "bind_private_port", unexpected)
    monkeypatch.setattr(portal.error_log, "log", lambda msg, **kw: errors.append(kw["code"]))
    room, fallback = portal.bind_room_server(("192.168.1.9", 666), "123456", None)
    assert attempts == [*range(666, 676), 8080]
    assert room.server_address[1] == 8080 and fallback
    assert errors == ["entry.node_port_needs_setup"]


def test_explicit_port_is_preserved(monkeypatch):
    attempts = []
    monkeypatch.setattr(portal, "_PortalHTTPServer",
                        lambda address, *a, **k: attempts.append(address[1]) or object())
    assert portal.bind_room_server(("192.168.1.9", 51000), "123456", None)[1] is False
    assert attempts == [51000]


def test_server_adopts_existing_listener_without_rebinding():
    # Real loopback only, no privileged ports or native helper.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        address = listener.getsockname()
        server = portal._PortalHTTPServer(address, "123456", lambda *_: None,
                                          listener=listener)
        try:
            assert server.socket is listener
            assert server.server_address == address
            assert server.server_port == address[1]
        finally:
            server.server_close()


def test_slow_helper_consumes_one_aggregate_budget(monkeypatch):
    attempts, helper_calls = [], []
    now = [100.0]

    def server(address, *args, **kwargs):
        attempts.append(address[1])
        if address[1] < 1024:
            raise PermissionError(errno.EACCES, "privileged")
        return SimpleNamespace(server_address=address)

    def bind(ip, port, *, timeout):
        helper_calls.append((port, timeout))
        now[0] += timeout
        return None

    monkeypatch.setattr(portal, "_PortalHTTPServer", server)
    monkeypatch.setattr(portal, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(lan80_provider, "node_helper_available", lambda _: True)
    monkeypatch.setattr(lan80_provider, "bind_private_port", bind)
    monkeypatch.setattr(portal.error_log, "log", lambda *a, **kw: None)
    room, fallback = portal.bind_room_server(("192.168.1.9", 666), "123456", None)
    assert helper_calls == [(666, portal.NODE_HELPER_BUDGET_S)]
    assert attempts == [*range(666, 676), 8080]
    assert room.server_address[1] == 8080 and fallback
