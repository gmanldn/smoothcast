"""Role, wording, ordering and redaction rules of node_profile (#3098)."""
from __future__ import annotations

import dataclasses
from pathlib import Path
import sys
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import node_profile as np_


def record(**kw):
    base = dict(node_id="n1", name="Den", status="active", capabilities=(), version="1.2.3", platform="linux",
                addresses=("10.0.0.2",), mesh_port=0, room_port=0, targets=(), clients=(), sources=(),
                edges=(), boot_epoch=0)
    base.update(kw)
    return NS(**base)


@pytest.mark.parametrize("seconds,text", [
    (0, "under a minute"), (59, "under a minute"), (60, "1 min"), (3599, "59 min"), (3600, "1 h 0 min"),
    (3 * 3600 + 12 * 60, "3 h 12 min"), (86399, "23 h 59 min"), (86400, "1 d 0 h"), (90000 + 3600, "1 d 2 h"),
    (10 * 86400 + 5 * 3600 + 59, "10 d 5 h")])
def test_uptime_text_buckets(seconds, text):
    assert np_.uptime_text(1000, 1000 + seconds) == text


@pytest.mark.parametrize("boot,now", [
    (1000, None), (1000, float("nan")), (1000, float("inf")), (0, 5000), (-5, 5000), (True, 5000),
    (1000.5, 5000), ("1000", 5000), (2000, 1000)])
def test_uptime_text_unusable_inputs_are_empty_not_wrong(boot, now):
    assert np_.uptime_text(boot, now) == ""


@pytest.mark.parametrize("kw,role", [
    ({}, "Node"), ({"local_id": "n1"}, "This device"), ({"primary_id": "n1"}, "Primary"),
    ({"local_id": "n1", "primary_id": "n1"}, "This device"), ({"local_id": "x", "primary_id": "y"}, "Node")])
def test_roles(kw, role):
    assert np_.profile(record(), **kw).role == role


def test_draining_overrides_every_role():
    assert np_.profile(record(status="draining"), local_id="n1", primary_id="n1").role == "Leaving"


def test_capabilities_use_text_table_with_fallback_sorted_by_key():
    p = np_.profile(record(capabilities=("zeta-thing", "relay", "cast", "library")))
    assert p.capabilities == ("Casts to Chromecast", "Shares a media library", "Relays media for other nodes",
                              "Zeta thing")


@pytest.mark.parametrize("mesh,room,text", [(0, 0, ""), (7000, 0, "mesh 7000"), (0, 8080, "room 8080"),
                                            (7000, 8080, "mesh 7000, room 8080")])
def test_ports(mesh, room, text):
    assert np_.profile(record(mesh_port=mesh, room_port=room)).ports == text


def test_targets_clients_sources_are_sorted_and_complete():
    r = record(
        targets=(NS(name="tv", kind="cast", state="idle"), NS(name="Bar", kind="dlna", state="busy")),
        clients=(NS(name="zed", role="guest"), NS(name="", role="admin"), NS(name="Amy", role="member")),
        sources=(NS(count=1, kind="video", formats=()), NS(count=3, kind="music", formats=("flac", "mp3"))),
        addresses=["10.0.0.2", "fe80::1"])
    p = np_.profile(r)
    assert p.targets == ("Bar (dlna, busy)", "tv (cast, idle)")
    assert p.clients == ("admin (admin)", "Amy (member)", "zed (guest)")
    assert p.sources == ("1 video file", "3 music files · flac, mp3")
    assert p.addresses == ("10.0.0.2", "fe80::1") and isinstance(p.addresses, tuple)


def test_links_cover_every_edge_state_and_sort_by_kind_then_peer():
    edges = (NS(peer="b", peer_kind="node", reason="timeout", last_ok_ms=5, rtt_ms=1),
             NS(peer="a", peer_kind="node", reason="", last_ok_ms=None, rtt_ms=None),
             NS(peer="tv", peer_kind="target", reason="", last_ok_ms=9, rtt_ms=12),
             NS(peer="c", peer_kind="node", reason="", last_ok_ms=9, rtt_ms=None))
    links = np_.profile(record(edges=edges)).links
    assert [(k.peer, k.healthy, k.text) for k in links] == [
        ("a", False, "never reached"), ("b", False, "failing: timeout"), ("c", True, "reachable"),
        ("tv", True, "12 ms")]
    assert isinstance(links[0], np_.Link)


def test_reason_beats_last_ok():
    link = np_._link(NS(peer="p", peer_kind="node", reason="refused", last_ok_ms=3, rtt_ms=2))
    assert link.healthy is False and link.text == "failing: refused"


def test_headline_pluralisation_and_uptime():
    one = np_.profile(record(targets=(NS(name="t", kind="cast", state="idle"),), clients=(NS(name="a", role="r"),)))
    assert one.headline == "v1.2.3 · 1 target · 1 client" and one.uptime == ""
    two = np_.profile(record(targets=(NS(name="a", kind="k", state="s"),) * 2, boot_epoch=10000 - 7200), now=10000)
    assert two.headline == "v1.2.3 · 2 targets · 0 clients · up 2 h 0 min" and two.uptime == "2 h 0 min"


def test_redact_strips_private_fields_but_keeps_identity():
    client = dataclasses.make_dataclass("C", ["name", "role"])("Amy", "member")
    rec = dataclasses.make_dataclass("R", ["node_id", "addresses", "edges", "sources", "clients"])(
        "n1", ("10.0.0.2",), (1,), (2,), (client,))
    out = np_.redact(rec)
    assert (out.node_id, out.addresses, out.edges, out.sources) == ("n1", (), (), ())
    assert out.clients[0].name == "" and out.clients[0].role == "member"
    assert rec.addresses == ("10.0.0.2",) and rec.clients[0].name == "Amy"      # original untouched


def test_as_dict_is_json_ready_and_nested_links_are_dicts():
    import json
    r = record(edges=(NS(peer="a", peer_kind="node", reason="", last_ok_ms=1, rtt_ms=3),),
               capabilities=("cast",))
    d = np_.as_dict(np_.profile(r))
    assert d["links"] == [{"peer": "a", "peer_kind": "node", "healthy": True, "text": "3 ms"}]
    assert d["capabilities"] == ("Casts to Chromecast",) or d["capabilities"] == ["Casts to Chromecast"]
    json.dumps(d)


def test_profile_is_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        np_.profile(record()).name = "x"
