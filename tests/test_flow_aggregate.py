"""Identifier-free diagnostics over the existing node-local flow ring."""
import json

from flow_ring import FlowRing
from media_activity import StreamActivity


def test_owned_delivery_is_observed_without_an_extra_collector():
    now = [100.0]
    activity = StreamActivity(lambda: now[0])
    with activity.serving("192.168.1.9") as sent:
        sent.add(150_000)
        now[0] += 1
    out = activity.flows.aggregate_summary(now[0])
    assert out["coverage"] == "smoothcast_owned_flows"
    assert out["sample_count"] == 3
    assert out["event_counts"]["media"] == {"open": 1, "data": 1, "close": 1,
                                           "reset": 0, "timeout": 0}
    assert out["data_64kib_blocks"]["media"] == 2
    assert "192.168.1.9" not in json.dumps(out)
    assert activity.flows.summary(now[0])["flows"][0]["peer"] == "192.168.1.9"


def test_aggregate_does_not_expose_peers_exact_sizes_or_event_times():
    first, second = FlowRing(), FlowRing()
    for ring, peer, size, at in ((first, "private-tv", 65537, 91.0),
                                 (second, "https://private.example/title", 66000, 99.0)):
        assert ring.record(peer, "media", "data", size, now=at)
        assert ring.record(peer, "control", "timeout", now=at)
    out = first.aggregate_summary(100.0)
    assert out == second.aggregate_summary(100.0)
    assert set(out) == {"schema", "coverage", "window_s", "sample_count", "at_capacity",
                        "event_counts", "data_64kib_blocks"}
    assert set(out["event_counts"]) == {"media", "control", "mesh", "discovery"}
    assert out["event_counts"]["control"]["timeout"] == 1
    assert out["data_64kib_blocks"]["media"] == 1


def test_window_excludes_old_and_future_samples_and_clear_removes_evidence():
    ring = FlowRing()
    for at in (69.9, 70.0, 100.0, 100.1):
        assert ring.record("tv", "mesh", "data", 65536, now=at)
    out = ring.aggregate_summary(100.0)
    assert out["window_s"] == 30.0 and out["sample_count"] == 2
    assert out["data_64kib_blocks"]["mesh"] == 2
    assert ring.aggregate_summary(200.0)["sample_count"] == 0
    ring.clear()
    assert ring.aggregate_summary(100.0)["sample_count"] == 0


def test_saturation_is_visible_and_output_cardinality_is_fixed():
    ring = FlowRing(maxlen=16)
    for index in range(100):
        assert ring.record(f"peer-{index}", "media", "data", 65536, now=100.0)
    out = ring.aggregate_summary(100.0)
    assert out["at_capacity"] is True and out["sample_count"] == 16
    assert out["data_64kib_blocks"]["media"] == 16
    assert out["event_counts"]["media"]["data"] == 16
    assert len(json.dumps(out)) < 1024
    assert not FlowRing().aggregate_summary(100.0)["at_capacity"]


def test_non_data_events_do_not_contribute_bytes_and_extreme_counts_are_bounded():
    ring = FlowRing()
    assert ring.record("tv", "control", "open", 65536, now=100.0)
    assert ring.record("tv", "media", "data", 10**100, now=100.0)
    out = ring.aggregate_summary(100.0)
    assert out["data_64kib_blocks"]["control"] == 0
    assert out["data_64kib_blocks"]["media"] == 2**32 - 1
    assert out["event_counts"]["control"]["open"] == 1
