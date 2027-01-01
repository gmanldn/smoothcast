"""Automatic node-port allocation and prebound socket adoption (#3858)."""
import errno
import socket
import sys
from types import SimpleNamespace


import lan80_provider
import portal


import pytest


@pytest.fixture(autouse=True)
def _no_preferred_wait(monkeypatch):
    # Mocked scans must not sleep; the retry has its own real-socket tests below,
    # which set their own wait strictly. raising=False keeps a renamed constant
    # from erroring every test at setup and hiding the real regression.
    monkeypatch.setattr(portal, "PREFERRED_PORT_WAIT_S", 0, raising=False)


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


def _free_base():
    for base in range(41000, 60000, 20):
        probes = []
        try:
            for port in range(base, base + 10):
                probe = socket.socket()
                probe.bind(("127.0.0.1", port))
                probes.append(probe)
            return base
        except OSError:
            continue
        finally:
            for probe in probes:
                probe.close()
    raise AssertionError("no free port block")


def _previous_generation(base):
    holder = socket.socket()
    if sys.platform == "win32":
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", base))
    holder.listen(1)
    return holder


def test_preferred_port_adopted_when_previous_generation_releases_it(monkeypatch):
    import threading
    base = _free_base()
    monkeypatch.setattr(portal, "DEFAULT_ROOM_PORT", base)
    monkeypatch.setattr(portal, "PREFERRED_PORT_WAIT_S", 5.0)
    holder = _previous_generation(base)
    threading.Timer(0.4, holder.close).start()
    room, fallback = portal.bind_room_server(("127.0.0.1", base), "123456", None)
    try:
        assert room.server_address[1] == base and not fallback
    finally:
        room.server_close()
        holder.close()


def test_preferred_port_retry_is_bounded(monkeypatch):
    base = _free_base()
    monkeypatch.setattr(portal, "DEFAULT_ROOM_PORT", base)
    monkeypatch.setattr(portal, "PREFERRED_PORT_WAIT_S", 0.6)
    holder = _previous_generation(base)
    try:
        room, fallback = portal.bind_room_server(("127.0.0.1", base), "123456", None)
        try:
            assert room.server_address[1] == base + 1 and fallback
        finally:
            room.server_close()
    finally:
        holder.close()


def test_helper_budget_is_the_documented_startup_cap():
    assert portal.NODE_HELPER_BUDGET_S == 2.5


def test_missing_v2_helper_skips_every_helper_launch(monkeypatch):
    attempts, probes = [], []

    def server(address, *args, **kwargs):
        attempts.append(address[1])
        if address[1] < 1024:
            raise PermissionError(errno.EACCES, "privileged")
        return SimpleNamespace(server_address=address)

    monkeypatch.setattr(portal, "_PortalHTTPServer", server)
    monkeypatch.setattr(lan80_provider, "node_helper_available",
                        lambda ip: probes.append(ip) or False)
    monkeypatch.setattr(lan80_provider, "bind_private_port",
                        lambda *a, **k: pytest.fail("helper must not launch when absent"))
    monkeypatch.setattr(portal.error_log, "log", lambda *a, **kw: None)
    room, fallback = portal.bind_room_server(("192.168.1.9", 666), "123456", None)
    assert len(probes) == 1
    assert 8080 in attempts and fallback


def test_two_live_rooms_cannot_bind_the_same_port():
    first = portal._PortalHTTPServer(("127.0.0.1", 0), "123456", None)
    try:
        if sys.platform == "win32":
            assert first.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE)
            assert not first.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR)
        with pytest.raises(OSError) as blocked:
            portal._PortalHTTPServer(first.server_address, "654321", None)
        assert portal._port_is_taken(blocked.value)
        # A failed rival must not invalidate the first listener.
        with socket.create_connection(first.server_address, timeout=2):
            pass
    finally:
        first.server_close()


def _refused_port_waits(monkeypatch, refusal, helper):
    """How often the start-up slept for the preferred port when its bind raises *refusal*."""
    def server(address, *args, **kwargs):
        if address[1] < 1024:
            raise refusal
        return SimpleNamespace(server_address=address, server_close=lambda: None)

    clock, naps = [0.0], []

    def sleep(seconds):
        naps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(portal, "_PortalHTTPServer", server)
    monkeypatch.setattr(portal, "PREFERRED_PORT_WAIT_S", 3.0)
    monkeypatch.setattr(portal, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(lan80_provider, "node_helper_available", lambda _address: helper)
    monkeypatch.setattr(lan80_provider, "bind_private_port", lambda *_a, **_k: None)
    room, fallback = portal.bind_room_server(("192.168.0.200", 666), "123456", None)
    assert fallback and room.server_address[1] == portal.FALLBACK_ROOM_PORT
    return len(naps)


def test_a_port_this_user_may_never_open_is_not_waited_for(monkeypatch):
    """Every start was 3 s longer on a computer without the port helper (#10798)."""
    assert _refused_port_waits(monkeypatch, PermissionError(errno.EACCES, "privileged"), helper=False) == 0


@pytest.mark.parametrize("kind", ["in use", "in use on Windows", "helper not ready"])
def test_a_port_that_may_still_come_free_is_waited_for(monkeypatch, kind):
    refusal = OSError(errno.EADDRINUSE, "in use") if kind == "in use" else PermissionError(errno.EACCES, "denied")
    if kind == "in use on Windows":
        refusal.winerror = 10013
    assert _refused_port_waits(monkeypatch, refusal, helper=kind == "helper not ready") >= 10
