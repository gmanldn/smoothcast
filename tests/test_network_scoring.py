import pytest

import network_scoring as n
from network_scoring import Candidate as C


@pytest.mark.parametrize("name,expected", [
    ("Ethernet", "physical"), ("Wi-Fi", "physical"), ("eth0", "physical"), ("wlp3s0", "physical"),
    ("vEthernet (WSL)", "virtual"), ("docker0", "virtual"), ("VMware Network Adapter VMnet8", "virtual"),
    ("Loopback Pseudo-Interface 1", "virtual"), ("VirtualBox Host-Only", "virtual"),
    ("wg0", "tunnel"), ("Tailscale", "tunnel"), ("tun0", "tunnel"), ("utun3", "tunnel"),
])
def test_kind(name, expected):
    assert n.kind(name) == expected


def test_physical_beats_virtual_and_vpn_by_default():
    cands = [C("docker0", "172.17.0.1"), C("tun0", "10.8.0.2"), C("Ethernet", "192.168.1.20")]
    assert n.best(cands).name == "Ethernet"


def test_route_to_receiver_wins_even_when_virtual():
    cands = [C("Ethernet", "192.168.1.20"), C("vEthernet (Default Switch)", "172.20.0.1")]
    assert n.best(cands, route_name="vEthernet (Default Switch)").name.startswith("vEthernet")


def test_user_preference_beats_heuristics_but_not_the_route():
    cands = [C("Ethernet", "192.168.1.20"), C("Wi-Fi", "192.168.1.30")]
    assert n.best(cands, preferred="Wi-Fi").name == "Wi-Fi"
    assert n.best(cands, preferred="Wi-Fi", route_name="Ethernet").name == "Ethernet"


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "0.0.0.0", "fe80::1%eth0", "224.0.0.1", "not-an-ip"])
def test_never_advertise_unusable_addresses(address):
    assert n.score(C("Ethernet", address)) < 0
    assert n.best([C("Ethernet", address)]) is None


def test_down_adapter_is_skipped_and_ipv4_preferred_on_a_tie():
    assert n.best([C("Ethernet", "192.168.1.5", up=False)]) is None
    both = [C("eth0", "fd00::5"), C("eth1", "192.168.1.5")]
    assert n.best(both).address == "192.168.1.5"


def test_tunnel_warning_only_for_tunnels():
    assert "split tunnelling" in n.tunnel_warning(C("wg0", "10.0.0.2"))
    assert n.tunnel_warning(C("Ethernet", "192.168.1.2")) is None
    assert n.tunnel_warning(None) is None


def test_local_area_connection_is_not_mistaken_for_loopback():
    import network_routes as nr
    ranked = dict(nr.score_interfaces(
        ["Local Area Connection", "lo", "lo0", "Loopback Pseudo-Interface 1", "lowpan0"]))
    assert ranked["Local Area Connection"] == 50
    assert ranked["lowpan0"] == 50
    assert ranked["lo"] == ranked["lo0"] == ranked["Loopback Pseudo-Interface 1"] == 0


def test_receiver_url_rejects_unusable_ports_without_raising():
    import network_routes as nr
    for bad in (None, "abc", 0, 65536, -1, True, float("inf")):
        assert nr.receiver_url("192.168.1.5", bad) is None
    assert nr.receiver_url("192.168.1.5", "8080", "x") == "http://192.168.1.5:8080/x"
