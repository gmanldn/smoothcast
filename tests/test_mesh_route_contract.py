"""Granite 1: route suggestions are deterministic, never stale authority."""
from dataclasses import replace
from itertools import permutations

import pytest

from mesh_cast_planner import Capacity, NoRoute, Plan, Request, select
from mesh_visibility import Seen, TargetEntry


class Matrix:
    def __init__(self, *seen):
        self.entry = TargetEntry("tv", "TV", ("cast",), (), ("h264",), tuple(seen), "ready")

    def get(self, target_id):
        return self.entry if target_id == self.entry.id else None


def request(kind="seekable_media"):
    return Request("tv", "local", kind, "h264", "session", "room")


def capacity(node, **changes):
    return replace(Capacity(node, 0, frozenset({"h264"}), frozenset(), frozenset(),
                            1, True, True, True, 5), **changes)


@pytest.mark.parametrize("changes,reason", [
    ({"lease_approved": False}, "lease_unverified"),
    ({"can_reach_source": False}, "source_unreachable"),
    ({"spare_streams": 0}, "resource_exhausted"),
    ({"observed_age_ms": 5001}, "target_unreachable"),
])
def test_ineligible_sticky_route_fails_over_or_refuses(changes, reason):
    old = Plan("fast", "tv", "range_proxy", "local", "session")
    fast = capacity("fast", rtt_ms=1)
    spare = capacity("spare", rtt_ms=40)
    matrix = Matrix(Seen("fast", "ready", 0), Seen("spare", "ready", 0))
    assert select(request(), matrix, (fast, spare), current=old) == old
    failed = replace(fast, **changes)
    assert select(request(), matrix, (failed, spare), current=old) == Plan(
        "spare", "tv", "range_proxy", "local", "session")
    result = select(request(), matrix, (failed,), current=old)
    assert isinstance(result, NoRoute) and result.code == reason
    assert select(request(), matrix, (fast, spare), current=old) == old


def test_independent_freshness_boundaries_and_preflight():
    node = capacity("fast", observed_age_ms=5000)
    exact = Matrix(Seen("fast", "ready", 15000))
    result = select(request(), exact, (node,))
    assert isinstance(result, Plan) and result.requires_preflight is True
    for seen in (Seen("fast", "ready", 15001), Seen("fast", "busy", 0),
                 Seen("fast", "ready", -1), Seen("fast", "ready", True)):
        assert isinstance(select(request(), Matrix(seen), (node,), current=result), NoRoute)
    assert isinstance(select(request(), exact, (replace(node, observed_age_ms=5001),),
                             current=result), NoRoute)


@pytest.mark.parametrize("kind,mode", [("seekable_media", "transcode"), ("live_mirror", "live_relay")])
def test_remote_processing_requires_measured_link_but_local_does_not(kind, mode):
    req = request(kind)
    codecs = ({"codecs_direct": frozenset(), "codecs_transcode": frozenset({"h264"})}
              if mode == "transcode" else {})
    remote = capacity("fast", link_measured=False, **codecs)
    local = capacity("local", link_measured=False, **codecs)
    refused = select(req, Matrix(Seen("fast", "ready", 0)), (remote,))
    assert isinstance(refused, NoRoute) and refused.code == "format_unsupported"
    measured = replace(remote, link_measured=True)
    assert select(req, Matrix(Seen("fast", "ready", 0)), (measured,)).mode == mode
    assert select(req, Matrix(Seen("local", "ready", 0)), (local,)).mode == mode


def test_route_preference_is_cost_then_latency_then_id_with_stickiness():
    direct = capacity("local", rtt_ms=100)
    proxy_a = capacity("a", rtt_ms=20)
    proxy_b = capacity("b", rtt_ms=20)
    proxy_c = capacity("c", rtt_ms=1)
    for nodes in permutations((direct, proxy_a, proxy_b, proxy_c)):
        matrix = Matrix(*(Seen(n.node_id, "ready", 0, n.rtt_ms) for n in nodes))
        assert select(request(), matrix, nodes) == Plan("local", "tv", "direct", "local", "session")
    matrix = Matrix(*(Seen(n.node_id, "ready", 0, 1) for n in (proxy_b, proxy_a, proxy_c)))
    assert select(request(), matrix, (proxy_b, proxy_a, proxy_c)).processing_node_id == "c"
    for nodes in permutations((proxy_a, proxy_b)):
        assert select(request(), matrix, nodes).processing_node_id == "a"
    sticky = Plan("b", "tv", "range_proxy", "local", "session")
    assert select(request(), matrix, (proxy_a, proxy_b, proxy_c), current=sticky) == sticky
    assert select(request(), matrix, (proxy_a, proxy_b, proxy_c),
                  current=replace(sticky, session_id="retired")).processing_node_id == "c"
