"""Receiver-facing URLs bracket IPv6 and never publish host-only addresses (#210)."""
import pytest

import network_routes as nr


@pytest.mark.parametrize("host, expected", [
    ("192.168.1.20", "http://192.168.1.20:8767/movie.m3u8"),
    ("fd12:3456::20", "http://[fd12:3456::20]:8767/movie.m3u8"),
    ("[2001:db8::1]", "http://[2001:db8::1]:8767/movie.m3u8"),
    ("2001:0db8:0000::0001", "http://[2001:db8::1]:8767/movie.m3u8"),
])
def test_publishable_hosts(host, expected):
    assert nr.receiver_url(host, 8767, "/movie.m3u8") == expected


@pytest.mark.parametrize("host", [
    "fe80::1", "fe80::1%eth0", "[fe80::1%25wlan0]", "::1", "::", "127.0.0.1",
    "169.254.1.2", "ff02::1", "0.0.0.0", "", "tv.local", "not an ip",
])
def test_host_only_or_invalid_addresses_are_never_published(host):
    assert nr.receiver_url_host(host) is None
    assert nr.receiver_url(host, 8767, "x") is None


def test_rejects_invalid_port():
    assert nr.receiver_url("192.168.1.20", 0) is None
    assert nr.receiver_url("192.168.1.20", 70000) is None


class _Sock:
    def __init__(self, addr=None, fail=False):
        self.addr, self.fail = addr, fail

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def connect(self, _t):
        if self.fail:
            raise OSError("unreachable")

    def getsockname(self):
        return (self.addr, 0, 0, 0)


def test_route_source6_accepts_global_and_ula_only():
    import network_routes as nr
    for good in ("2001:db8::5", "fd12:3456::9"):
        assert nr.route_source6("2001:db8::1", socket_factory=lambda *a: _Sock(good)) == (good, None)
    for bad in ("fe80::1", "fe80::1%eth0", "::1", "::"):
        src, why = nr.route_source6("2001:db8::1", socket_factory=lambda *a: _Sock(bad))
        assert src is None and why


def test_route_source6_reports_unroutable():
    import network_routes as nr
    src, why = nr.route_source6("2001:db8::1", socket_factory=lambda *a: _Sock(fail=True))
    assert src is None and "OSError" in why


def test_score_interfaces_prefers_route_then_real_nics():
    import network_routes as nr
    names = ["lo", "docker0", "tun0", "eth0", "wlan0", "br-1a2b"]
    assert [n for n, _ in nr.score_interfaces(names)] == ["eth0", "wlan0", "tun0", "docker0", "br-1a2b", "lo"]
    assert nr.score_interfaces(names, route_iface="tun0")[0][0] == "tun0"   # tunnel is the real route


def test_classify_topology_cases():
    import network_routes as nr
    c = nr.classify_topology
    base = dict(receiver="192.168.1.50", tcp_ok=True, discovered=True)
    assert c(source=None, **base)[0] == "no_route"
    assert c(source="192.168.1.9", route_iface="wg0", **base)[0] == "vpn_route"
    assert c(source="10.0.0.9", receiver="192.168.1.50", tcp_ok=False, discovered=None)[0] == "other_subnet"
    assert c(source="192.168.1.9", receiver="192.168.1.50", tcp_ok=False, discovered=None)[0] == "client_isolation"
    assert c(source="192.168.1.9", receiver="192.168.1.50", tcp_ok=True, discovered=False)[0] == "mdns_blocked"
    assert c(source="192.168.1.9", **base) == ("ok", "")
    assert c(source="10.0.0.9", receiver="192.168.1.50", tcp_ok=True, discovered=True)[0] == "ok"   # routed fine


def test_classify_topology_uses_family_appropriate_subnet_and_rejects_family_mismatch():
    import network_routes as nr
    c = nr.classify_topology
    assert c(source="fd00:1::2", receiver="fd00:1::9", tcp_ok=False,
             discovered=None)[0] == "client_isolation"
    assert c(source="fd00:1::2", receiver="fd00:2::9", tcp_ok=False,
             discovered=None)[0] == "other_subnet"
    assert c(source="192.168.1.25", receiver="fd00:1::9", tcp_ok=False,
             discovered=None)[0] == "other_subnet"
    assert c(source="fd00:1::2", receiver="not-an-address", tcp_ok=False,
             discovered=None)[0] == "other_subnet"
    assert c(source="192.168.1.25", receiver="192.168.1.41", tcp_ok=False,
             discovered=None, netmask_bits=33)[0] == "other_subnet"
