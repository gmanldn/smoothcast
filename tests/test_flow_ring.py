"""Flow ring: bounded, metadata-only, and honest about what it can tell (pure)."""
from __future__ import annotations

import flow_ring
from flow_ring import FlowRing


def _feed(ring, peer, times, size=1000, kind="media"):
    ring.record(peer, kind, "open", now=times[0])
    for at in times[1:]:
        ring.record(peer, kind, "data", size, now=at)


def test_ring_is_bounded_and_refuses_malformed_samples():
    ring = FlowRing(maxlen=16)
    for i in range(100):
        assert ring.record("tv", "media", "data", 1, now=float(i))
    assert ring.summary(now=100.0, window=1000)["samples"] == 16
    for bad in (("", "media", "data", 1, 1.0), ("tv", "other", "data", 1, 1.0), ("tv", "media", "peek", 1, 1.0),
                ("tv", "media", "data", -1, 1.0), ("tv", "media", "data", 1, float("nan")),
                ("x" * 200, "media", "data", 1, 1.0), ("tv", "media", "data", True, 1.0)):
        peer, kind, event, size, at = bad
        assert ring.record(peer, kind, event, size, now=at) is False


def test_steady_flow_reports_throughput_and_a_healthy_cause():
    ring = FlowRing()
    _feed(ring, "tv", [float(i) for i in range(11)])
    out = ring.summary(now=10.5, window=10.0)
    (flow,) = out["flows"]
    assert flow["bytes"] == 10000 and flow["bytes_per_s"] == 1000.0 and flow["stalls"] == 0
    assert out["cause"] == "Network looks healthy."


def test_gap_while_open_is_a_stall_and_blames_wifi_or_tv_not_the_file():
    ring = FlowRing()
    _feed(ring, "tv", [0.0, 1.0, 2.0, 7.0, 8.0])
    out = ring.summary(now=8.2, window=30.0)
    (flow,) = out["flows"]
    assert flow["stalls"] == 1 and flow["longest_stall"] == 5.0 and flow["stalled_now"] is False
    assert "paused briefly" in out["cause"]


def test_flow_silent_right_now_is_reported_as_stalled_now():
    ring = FlowRing()
    _feed(ring, "tv", [0.0, 1.0, 2.0])
    out = ring.summary(now=9.0, window=30.0)
    assert out["flows"][0]["stalled_now"] is True
    assert "stopped reading the video" in out["cause"]


def test_closed_flow_is_never_a_stall_and_reset_names_the_tv():
    ring = FlowRing()
    _feed(ring, "tv", [0.0, 1.0])
    ring.record("tv", "media", "close", now=1.5)
    assert ring.summary(now=30.0, window=60.0)["flows"][0]["stalled_now"] is False
    ring.record("tv", "media", "reset", now=31.0)
    assert "closed the video connection" in ring.summary(now=31.5, window=60.0)["cause"]


def test_samples_outside_the_window_are_ignored_and_empty_says_so():
    ring = FlowRing()
    assert flow_ring.explain([]) == "No network activity recorded yet."
    _feed(ring, "tv", [0.0, 1.0])
    assert ring.summary(now=500.0, window=30.0)["samples"] == 0


def test_control_timeouts_blame_the_tv_not_the_video():
    ring = FlowRing()
    ring.record("tv", "control", "open", now=1.0)
    ring.record("tv", "control", "timeout", now=2.0)
    assert "slow to answer commands" in ring.summary(now=3.0)["cause"]


def test_ring_stores_no_payload_only_five_scalar_fields():
    ring = FlowRing()
    ring.record("tv", "media", "data", 5, now=1.0)
    assert ring._samples[0] == (1.0, "tv", "media", "data", 5)
