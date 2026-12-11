"""Extra branch coverage for LAN adapter scoring (#210)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import network_scoring as ns
from network_scoring import Candidate


@pytest.mark.parametrize("name,expected", [
    ("eth0", "physical"), ("enp3s0", "physical"), ("Wi-Fi", "physical"), ("wlan0", "physical"), ("", "physical"),
    ("lo", "virtual"), ("Loopback Pseudo-Interface 1", "virtual"),
    ("docker0", "virtual"), ("br-1a2b", "virtual"), ("veth12", "virtual"), ("virbr0", "virtual"),
    ("vEthernet (WSL)", "virtual"), ("VMware Network Adapter VMnet8", "virtual"), ("VirtualBox Host-Only", "virtual"),
    ("Hyper-V Virtual", "virtual"), ("WSL", "virtual"), ("Npcap Loopback", "virtual"), ("Bluetooth Network", "virtual"),
    ("isatap.x", "virtual"), ("Teredo Tunneling", "virtual"), ("6to4", "virtual"),
    ("tun0", "tunnel"), ("tap1", "tunnel"), ("wg0", "tunnel"), ("utun3", "tunnel"), ("ppp0", "tunnel"),
    ("tailscale0", "tunnel"), ("zt5u", "tunnel"), ("ZeroTier One", "tunnel"), ("OpenVPN TAP", "tunnel"),
    ("nordlynx", "tunnel"), ("proton0", "tunnel"), ("WireGuard", "tunnel"),
])
def test_kind(name, expected):
    assert ns.kind(name) == expected


def test_kind_ignores_surrounding_whitespace_and_does_not_match_inside_names():
    assert ns.kind("  docker0 ") == "virtual"
    assert ns.kind("eth-tun0") == "physical" and ns.kind("lounge") == "physical"
    assert ns.kind("lo") == "virtual" and ns.kind("local-net") == "physical"


@pytest.mark.parametrize("c", [
    Candidate("eth0", "192.168.1.5", up=False),
    Candidate("eth0", "not-an-ip"), Candidate("eth0", ""), Candidate("eth0", "300.1.1.1"),
    Candidate("eth0", "127.0.0.1"), Candidate("eth0", "::1"), Candidate("eth0", "0.0.0.0"), Candidate("eth0", "::"),
    Candidate("eth0", "224.0.0.1"), Candidate("eth0", "ff02::1"),
    Candidate("eth0", "fe80::1"), Candidate("eth0", "fe80::1%eth0"),
])
def test_unusable_candidates_score_negative(c):
    assert ns.score(c, route_name="eth0") == -1


def test_ipv4_private_physical_baseline_and_ipv6_and_public_variants():
    assert ns.score(Candidate("eth0", "192.168.1.5")) == 100 + 20 + 5
    assert ns.score(Candidate("eth0", "8.8.8.8")) == 100 + 5
    assert ns.score(Candidate("eth0", "fd00::5")) == 100 + 20
    assert ns.score(Candidate("eth0", "2001:4860::1")) == 100
    assert ns.score(Candidate("eth0", "fe80::1%eth0")) == -1
    assert ns.score(Candidate("tun0", "10.0.0.2")) == 10 + 25
    assert ns.score(Candidate("docker0", "172.17.0.1")) == 5 + 25


def test_route_name_beats_preferred_beats_kind():
    c = Candidate("tun0", "10.8.0.2")
    assert ns.score(c, route_name="tun0", preferred="tun0") == 1000 + 25
    assert ns.score(c, preferred="tun0") == 900 + 25
    assert ns.score(c, route_name="eth0", preferred="tun0") == 900 + 25
    assert ns.score(c, route_name="eth0", preferred="eth1") == 10 + 25
    assert ns.score(c, preferred="") == 10 + 25
    assert ns.score(c, route_name="") == 10 + 25            # empty route name matches no adapter


def test_best_picks_highest_and_breaks_ties_by_name_then_address():
    a, b = Candidate("eth0", "192.168.1.5"), Candidate("eth1", "192.168.1.6")
    assert ns.best([b, a]) == a
    same = [Candidate("eth0", "192.168.1.9"), Candidate("eth0", "192.168.1.2")]
    assert ns.best(same).address == "192.168.1.2"
    assert ns.best([a, b], preferred="eth1") == b


def test_best_prefers_physical_over_virtual_and_tunnel_unless_it_is_the_route():
    phys, vpn, dock = (Candidate("eth0", "192.168.1.5"), Candidate("tun0", "10.8.0.2"),
                       Candidate("docker0", "172.17.0.1"))
    assert ns.best([dock, vpn, phys]) == phys
    assert ns.best([dock, vpn, phys], route_name="tun0") == vpn
    assert ns.best([dock, vpn], route_name="missing") == vpn


def test_best_returns_none_when_nothing_usable():
    assert ns.best([]) is None
    assert ns.best([Candidate("eth0", "127.0.0.1"), Candidate("eth1", "x", up=False)]) is None


def test_best_skips_unusable_even_when_it_is_the_route():
    lo = Candidate("lo", "127.0.0.1")
    good = Candidate("eth0", "10.0.0.2")
    assert ns.best([lo, good], route_name="lo") == good


def test_candidate_is_frozen_and_hashable():
    c = Candidate("eth0", "10.0.0.1")
    assert c.up is True and hash(c) == hash(Candidate("eth0", "10.0.0.1"))
    with pytest.raises(AttributeError):
        c.up = False  # type: ignore[misc]


def test_tunnel_warning():
    assert ns.tunnel_warning(None) is None
    assert ns.tunnel_warning(Candidate("eth0", "10.0.0.1")) is None
    assert ns.tunnel_warning(Candidate("docker0", "172.17.0.1")) is None
    msg = ns.tunnel_warning(Candidate("wg0", "10.0.0.1"))
    assert msg and "VPN" in msg and "split tunnelling" in msg
