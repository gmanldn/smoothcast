"""Validation, ordering and sticky-plan coverage for the mesh cast planner (#564)."""
from __future__ import annotations

from dataclasses import replace

import pytest

import mesh_cast_planner as mcp
from mesh_cast_planner import Capacity, NoRoute, Plan, Request, select
from mesh_visibility import Seen, TargetEntry


class Matrix:
    def __init__(self, *seen):
        self.target = TargetEntry("tv", "TV", ("cast",), (), ("h264",), tuple(seen),
                                  seen[0].state if seen else "unreachable")

    def get(self, target_id):
        return self.target if target_id == "tv" else None


def req(**kw):
    base = dict(target_id="tv", source_node_id="a", source_kind="seekable_media",
                codec="h264", current_session="s1", room_id="room")
    return Request(**{**base, **kw})


def cap(node="a", **kw):
    base = dict(node_id=node, observed_age_ms=0, codecs_direct=frozenset({"h264"}),
                codecs_remux=frozenset(), codecs_transcode=frozenset(), spare_streams=1,
                link_measured=True, can_reach_source=True, lease_approved=True, rtt_ms=5)
    return Capacity(**{**base, **kw})


def ready(*nodes, rtt=None):
    return Matrix(*(Seen(n, "ready", 0, rtt) for n in nodes))


@pytest.mark.parametrize("bad", [
    dict(target_id=""), dict(target_id="has space"), dict(source_node_id="x" * 129),
    dict(current_session="a/b"), dict(room_id=None), dict(source_kind="file"),
    dict(codec="H264"), dict(codec=""), dict(codec="x" * 33), dict(codec=5),
])
def test_invalid_request_fields(bad):
    result = select(req(**bad), ready("a"), (cap(),))
    assert isinstance(result, NoRoute) and result.code == "invalid_request"
    assert result.message == mcp._MESSAGES["invalid_request"]


def test_non_request_object_is_invalid():
    assert select("tv", ready("a"), (cap(),)).code == "invalid_request"


@pytest.mark.parametrize("bad", [
    dict(observed_age_ms=-1), dict(spare_streams=2**31 + 1), dict(rtt_ms=True),
    dict(rtt_ms=1.5), dict(link_measured=1), dict(lease_approved="yes"),
    dict(can_reach_source=None), dict(node_id="bad id"),
    dict(codecs_direct={"h264"}), dict(codecs_remux=frozenset({"BAD"})),
    dict(codecs_transcode=frozenset({5})),
    dict(codecs_direct=frozenset(f"c{i}" for i in range(65))),
])
def test_invalid_capacity_fields(bad):
    assert select(req(), ready("a"), (cap(**bad),)).code == "invalid_request"


@pytest.mark.parametrize("nodes", [
    [], [cap("a"), cap("a")], ["a"], None,
])
def test_invalid_node_collections(nodes):
    arg = tuple(nodes) if isinstance(nodes, list) else nodes
    assert select(req(), ready("a"), arg).code == "invalid_request"
    # a list (not tuple) is rejected too
    assert select(req(), ready("a"), [cap()]).code == "invalid_request"


def test_node_count_boundary():
    ok = tuple(cap(f"n{i}") for i in range(mcp.MAX_NODES))
    assert isinstance(select(req(source_node_id="n0"), ready("n0"), ok), Plan)
    over = ok + (cap("extra"),)
    assert select(req(), ready("a"), over).code == "invalid_request"


def test_unknown_target_and_unreachable_vs_busy():
    class Empty:
        def get(self, _):
            return None
    assert select(req(), Empty(), (cap(),)).code == "target_missing"
    assert select(req(), Matrix(Seen("a", "unreachable", 0, reason="x")),
                  (cap(),)).code == "target_unreachable"
    assert select(req(), Matrix(Seen("a", "stale", 0), Seen("b", "busy", 0)),
                  (cap(),)).code == "target_busy"


def test_candidate_without_capacity_report_is_unreachable():
    assert select(req(), ready("b"), (cap("a"),)).code == "target_unreachable"


def test_capacity_age_boundary():
    assert isinstance(select(req(), ready("a"), (cap(observed_age_ms=mcp.MAX_AGE_MS),)), Plan)
    assert select(req(), ready("a"),
                  (cap(observed_age_ms=mcp.MAX_AGE_MS + 1),)).code == "target_unreachable"


def test_failure_reason_priority_prefers_lease_then_source_then_capacity():
    m = ready("a", "b", "c", "d")
    nodes = (cap("a", lease_approved=False), cap("b", can_reach_source=False),
             cap("c", spare_streams=0), cap("d", codecs_direct=frozenset()))
    assert select(req(), m, nodes).code == "lease_unverified"
    # an unreported candidate ranks below every concrete refusal
    assert select(req(), m, nodes[1:]).code == "source_unreachable"
    m2 = ready("b", "c", "d")
    assert select(req(), m2, nodes[1:]).code == "source_unreachable"
    assert select(req(), ready("c", "d"), nodes[2:]).code == "resource_exhausted"
    assert select(req(), ready("d"), nodes[3:]).code == "format_unsupported"


def test_cost_then_rtt_then_node_id_ordering():
    m = ready("a", "b", "c")
    # direct on local source beats a cheaper-rtt remux node
    nodes = (cap("a", rtt_ms=50), cap("b", rtt_ms=1, codecs_direct=frozenset(),
                                     codecs_remux=frozenset({"h264"})))
    assert select(req(), m, nodes).processing_node_id == "a"
    # equal cost (range_proxy): lower rtt wins, then node id
    nodes = (cap("b", rtt_ms=9), cap("c", rtt_ms=3))
    assert select(req(), ready("b", "c"), nodes).processing_node_id == "c"
    nodes = (cap("c", rtt_ms=3), cap("b", rtt_ms=3))
    assert select(req(), ready("b", "c"), nodes).processing_node_id == "b"


@pytest.mark.parametrize("kind, caps, mode", [
    ("seekable_media", dict(codecs_direct=frozenset(), codecs_transcode=frozenset({"h264"}),
                            link_measured=False), "transcode"),
    ("live_mirror", dict(link_measured=False), "live_relay"),
    ("live_mirror", dict(codecs_direct=frozenset(), codecs_remux=frozenset({"h264"})), None),
])
def test_mode_edge_cases_local_source_and_live(kind, caps, mode):
    # node 'a' is the local source here
    result = select(req(source_kind=kind), ready("a"), (cap("a", **caps),))
    if mode is None:
        assert isinstance(result, NoRoute) and result.code == "format_unsupported"
    else:
        assert result.mode == mode


def test_transcode_local_without_measured_link_allowed_remote_not():
    tc = dict(codecs_direct=frozenset(), codecs_transcode=frozenset({"h264"}), link_measured=False)
    assert select(req(), ready("a"), (cap("a", **tc),)).mode == "transcode"
    assert select(req(), ready("b"), (cap("a"), cap("b", **tc))).code == "format_unsupported"


def test_current_plan_is_kept_only_when_still_eligible_and_same_session():
    m = ready("a", "b")
    nodes = (cap("a", rtt_ms=50), cap("b", rtt_ms=1))
    current = Plan("a", "tv", "direct", "a", "s1")
    assert select(req(), m, nodes, current=current) is current
    assert select(req(), m, nodes, current=replace(current, session_id="old")).processing_node_id == "a"
    # sticky plan whose mode is no longer what the planner would produce is replaced
    stale = replace(current, mode="remux")
    assert select(req(), m, nodes, current=stale).mode == "direct"
    # a plan from another source or without preflight flag is ignored
    other = replace(current, source_node_id="z")
    assert select(req(), m, nodes, current=other) == current
    assert select(req(), m, nodes, current=replace(current, requires_preflight=False)) == current
    # a worse sticky plan is retained over a better candidate
    sticky = Plan("b", "tv", "range_proxy", "a", "s1")
    assert select(req(), m, nodes, current=sticky) is sticky
    assert select(req(), m, nodes, current="not a plan") == current


def test_all_messages_cover_every_emitted_code():
    for code in mcp._MESSAGES:
        assert mcp._error(code).message == mcp._MESSAGES[code]
