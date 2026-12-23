"""Light LAN sweep (#710): bounds, privacy and scheduling with fakes only. No real network."""
from __future__ import annotations

import ipaddress
import json
import random
import re
from types import SimpleNamespace

import lan_sweep
import room_survey
from test_portal import PortalRig

NET = ipaddress.IPv4Network("192.168.1.0/24")
ARP = [("192.168.1.1", "b0:be:76:aa:bb:cc"), ("192.168.1.40", "00:0e:58:11:22:33"),
       ("192.168.1.99", "de:ad:be:ef:00:01"), ("8.8.8.8", "b0:be:76:00:00:01"),
       ("192.168.2.5", "b0:be:76:00:00:02")]


class Scope:
    def __init__(self, cancel_after=None):
        self.waits, self.cancel_after = [], cancel_after

    def wait(self, timeout):
        self.waits.append(timeout)
        return self.cancel_after is not None and len(self.waits) > self.cancel_after


def make(**kw):
    probes = []
    args = dict(network=lambda: NET, neighbours=lambda: list(ARP), probe=probes.append,
                reverse=lambda ip: {"192.168.1.1": "router"}.get(ip, ""), rng=random.Random(1))
    args.update(kw)
    return lan_sweep.Sweeper(**args), probes


def test_network_is_private_own_subnet_capped_to_a_slash_24():
    assert lan_sweep.sweep_network("192.168.1.20", "255.255.255.0") == NET
    assert lan_sweep.sweep_network("10.1.2.3", "255.0.0.0") == ipaddress.IPv4Network("10.1.2.0/24")
    assert lan_sweep.sweep_network("172.16.5.9", "255.255.255.192") == ipaddress.IPv4Network("172.16.5.0/26")
    for bad in ("8.8.8.8", "127.0.0.1", "169.254.1.1", "::1", "nope"):
        assert lan_sweep.sweep_network(bad, "255.255.255.0") is None


def test_sweep_is_bounded_rate_limited_and_stays_in_subnet():
    sweeper, probes = make()
    scope = Scope()
    assert sweeper.sweep(scope) is True
    assert len(probes) == 254 == len(set(probes))
    assert all(ipaddress.IPv4Address(p) in NET for p in probes)
    delays = scope.waits[:-1]
    assert min(delays) >= 1 / lan_sweep.RATE and max(delays) <= 1 / lan_sweep.RATE + lan_sweep.JITTER_S
    assert probes != sorted(probes)  # shuffled, not a linear walk


def test_results_hold_only_ip_hostname_and_type_and_never_the_mac():
    sweeper, _ = make()
    sweeper.sweep(Scope())
    rows = {r["ip"]: r for r in sweeper.results()}
    assert set(rows) == {"192.168.1.1", "192.168.1.40", "192.168.1.99"}  # public / off-subnet rows dropped
    assert all(set(r) == {"ip", "hostname", "type"} for r in rows.values())
    assert rows["192.168.1.1"] == {"ip": "192.168.1.1", "hostname": "router", "type": "Router or access point"}
    assert rows["192.168.1.40"]["type"] == "Speaker" and rows["192.168.1.99"]["type"] == lan_sweep.DEFAULT_TYPE
    blob = json.dumps(sweeper.results()) + json.dumps(sweeper.status())
    assert not re.search(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", blob)


def test_cancel_stops_probing_and_keeps_previous_results():
    sweeper, probes = make()
    sweeper.sweep(Scope())
    before = sweeper.results()
    probes.clear()
    assert sweeper.sweep(Scope(cancel_after=5)) is False
    assert len(probes) <= 5 and sweeper.results() == before


def test_busy_host_skips_the_sweep_and_disabling_forgets_results():
    state = {"busy": True}
    sweeper, probes = make(busy=lambda: state["busy"])
    assert sweeper.sweep(Scope()) is False and probes == []
    state["busy"] = False
    sweeper.sweep(Scope())
    assert sweeper.results()
    sweeper.set_enabled(False)
    assert sweeper.results() == [] and sweeper.sweep(Scope()) is False


def test_passive_refresh_sends_nothing():
    sweeper, probes = make()
    sweeper.passive()
    assert probes == [] and len(sweeper.results()) == 3


def test_loop_spacing_backoff_and_cancellation():
    sweeper, probes = make(loaded=lambda: True)
    scope = Scope(cancel_after=40)
    sweeper.run(scope)
    assert probes == []  # loaded machine: never sweeps, only waits and passive reads
    assert max(scope.waits) <= lan_sweep.PASSIVE_S
    sweeper2, probes2 = make(loaded=lambda: False)  # idle host, independent of real load
    first = Scope(cancel_after=0)
    sweeper2.run(first)
    assert probes2 == []  # first sweep is delayed 20-60 s, never at once
    assert lan_sweep.FIRST_DELAY[0] <= first.waits[0] <= lan_sweep.FIRST_DELAY[1]


def test_ping_refuses_a_non_address(monkeypatch):
    called = []
    monkeypatch.setattr(lan_sweep.subprocess, "run", lambda *a, **k: called.append(a))
    import pytest
    with pytest.raises(ValueError):
        lan_sweep.ping("1.2.3.4; reboot")
    lan_sweep.ping("192.168.1.5")
    assert called[0][0] == ["ping", "-c", "1", "-W", "1", "-n", "192.168.1.5"]


def test_neighbour_table_reader_skips_incomplete_rows(tmp_path):
    f = tmp_path / "arp"
    f.write_text("IP address HW type Flags HW address Mask Device\n"
                 "192.168.1.5 0x1 0x2 aa:bb:cc:dd:ee:ff * eth0\n192.168.1.6 0x1 0x0 00:00:00:00:00:00 * eth0\n")
    assert lan_sweep.read_neighbours(str(f)) == [("192.168.1.5", "aa:bb:cc:dd:ee:ff")]


def test_survey_lists_swept_devices_host_only_and_marks_mesh_members():
    sweeper, _ = make()
    sweeper.sweep(Scope())
    nodes = [SimpleNamespace(node_id="n2", name="Study", addresses=("192.168.1.99",), platform="", version="3")]
    survey = room_survey.Survey(lambda: 0.0)
    snap = survey.snapshot(lambda: room_survey.collect(
        local_id="me", peers=[], mesh_nodes=nodes, receivers=((), ()), swept=sweeper.results()))
    host = room_survey.redact(snap, host=True)
    others = next(g for g in host["groups"] if g["id"] == "other")["entries"]
    assert {e["ip"] for e in others} == {"192.168.1.1", "192.168.1.40"}  # .99 is the mesh node, not duplicated
    assert next(e for e in others if e["ip"] == "192.168.1.1")["name"] == "router"
    assert next(e for e in others if e["ip"] == "192.168.1.40")["name"] == "Unnamed device"
    assert host["scan"]["enabled"] is True and "No ports" in host["scan"]["note"]
    guest = json.dumps(room_survey.redact(snap, host=False))
    assert "192.168" not in guest and "router" not in guest and "scan" not in json.loads(guest)


def test_host_toggles_scanning_through_the_endpoint_and_guests_cannot():
    rig = PortalRig()
    try:
        sweeper, _ = make()
        saved = []
        rig.server.survey_sweeper, rig.server.survey_prefs_save = sweeper, saved.append
        host_tok, host_csrf, _ = rig.server.create_session("Host", is_host=True)
        rig.server._sessions[rig.server._session_key(host_tok)].is_host = True
        guest_tok, guest_csrf, _ = rig.server.create_session("Guest", is_host=False)
        origin = f"http://{rig.host}"
        status, *_ = rig.request("POST", "/api/survey", {"scan": False}, cookie=f"sc_portal_session={guest_tok}",
                                 csrf=guest_csrf, origin=origin)
        assert status == 403 and sweeper.enabled
        status, *_ = rig.request("POST", "/api/survey", {"scan": "yes"}, cookie=f"sc_portal_session={host_tok}",
                                 csrf=host_csrf, origin=origin)
        assert status == 400
        status, *_ = rig.request("POST", "/api/survey", {"scan": False}, cookie=f"sc_portal_session={host_tok}",
                                 csrf=host_csrf, origin=origin)
        assert status == 200 and not sweeper.enabled and saved == [False]
    finally:
        rig.close()
