"""The proxy leaves this computer and its own IPv6 networks alone, at the moment it connects (#10889)."""
from __future__ import annotations

import ipaddress
import socket
import threading

import link_egress as eg
import pytest

HOME = ipaddress.ip_address("2a00:1450:4009:81f::5").packed


def reason(address: str) -> str:
    """Why an address is refused; nothing when it is not, also where this computer has no way to it."""
    try:
        eg.refuse_nearby(socket.AF_INET6 if ":" in address else socket.AF_INET, address)
    except eg.EgressDenied as denied:
        return str(denied)
    except OSError:
        pass
    return ""


def listener(address: str) -> socket.socket:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        return socket.create_server((address, 0), family=family)
    except OSError:
        pytest.skip(f"this computer has no {address}")


def lan_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        try:
            route.connect(("192.0.2.1", 9))
        except OSError:
            pytest.skip("this computer has no network")
        return route.getsockname()[0]


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "its address in the network"])
def test_this_computer_is_never_called(address):
    address = address if " " not in address else lan_address()
    with listener(address) as server:
        server.settimeout(0.3)
        with pytest.raises(eg.EgressDenied):
            eg.EgressProxy(None)._connector(server.family, address, server.getsockname()[1])
        with pytest.raises(TimeoutError):
            server.accept()


def test_a_connection_that_ends_here_after_all_is_closed(monkeypatch):
    """The network may change between the question and the connection."""
    monkeypatch.setattr(eg, "refuse_nearby", lambda family, address: None)
    with listener("127.0.0.1") as server:
        with pytest.raises(eg.EgressDenied, match="this computer"):
            eg.EgressProxy(None)._connector(socket.AF_INET, "127.0.0.1", server.getsockname()[1])


@pytest.mark.parametrize("prefix,address,near", [
    (64, "2a00:1450:4009:81f::99", True), (64, "2a00:1450:4009:81f::5", True), (64, "2a00:1450:4009:820::99", False),
    (48, "2a00:1450:4009:1::1", True), (48, "2a00:1450:400a::1", False),
    (128, "2a00:1450:4009:81f::99", True), (128, "2a00:1450:4009:820::1", False),  # given out alone
])
def test_the_networks_of_this_computer_are_left_out(monkeypatch, prefix, address, near):
    monkeypatch.setattr(eg, "_ipv6_addresses", lambda: [(ipaddress.ip_address("::1").packed, 128), (HOME, prefix)])
    assert ("own network" in reason(address)) is near


def test_another_network_counts_at_once(monkeypatch):
    now: list[tuple[bytes, int]] = []
    monkeypatch.setattr(eg, "_ipv6_addresses", lambda: now)
    assert reason("2a00:1450:4009:81f::99") == ""
    now.append((HOME, 64))
    assert "own network" in reason("2a00:1450:4009:81f::99")
    now.clear()
    assert reason("2a00:1450:4009:81f::99") == ""


@pytest.mark.parametrize("problem", [OSError("no"), ValueError("no"), AttributeError("no")])
def test_unreadable_addresses_cost_ipv6_only(monkeypatch, problem):
    def unreadable():
        raise problem
    monkeypatch.setattr(eg, "_ipv6_addresses", unreadable)
    assert "cannot be read" in reason("2606:4700::1111")
    assert reason("1.1.1.1") == ""


def test_the_system_names_its_own_addresses():
    with listener("::1"):
        found = eg._ipv6_addresses()
    assert (ipaddress.ip_address("::1").packed, 128) in found
    for packed, prefix in found:
        assert len(packed) == 16 and 0 < prefix <= 128
        address = str(ipaddress.ip_address(packed))
        if not address.startswith("fe80"):
            socket.create_server((address, 0), family=socket.AF_INET6).close()  # only possible on one of its own


def ask(proxy) -> str:
    near, far = socket.socketpair()
    with near:
        near.settimeout(10)
        worker = threading.Thread(target=proxy.serve, args=(far,))
        worker.start()
        near.sendall(b"CONNECT video.example:443 HTTP/1.1\r\n\r\n")
        status = near.recv(256).split(b"\r\n", 1)[0].decode()
    worker.join(10)
    return status


def resolver(host, port, type=None):
    return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700::1111", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]


def test_the_sites_next_address_is_used_when_one_is_refused():
    ends = []

    def connector(family, address, port):
        if family == socket.AF_INET6:
            raise eg.EgressDenied("near")
        here, there = socket.socketpair()
        ends.append(there)
        return here
    proxy = eg.EgressProxy(None, resolver=resolver, connector=connector)
    assert ask(proxy).endswith("200 Connection Established") and proxy.denied == 0
    ends[0].close()


def test_a_site_with_only_refused_addresses_is_forbidden():
    def connector(family, address, port):
        raise eg.EgressDenied("near")
    proxy = eg.EgressProxy(None, resolver=resolver, connector=connector)
    assert "403" in ask(proxy) and proxy.denied == 1
