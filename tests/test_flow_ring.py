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


def test_aggregate_counter_requires_authorisation_and_revocation_is_permanent():
    from flow_ring import AggregateCounterWindow

    refused = AggregateCounterWindow(authorised=False)
    assert not refused.sample(1, now=1)
    assert refused.snapshot(now=1) is None
    allowed = AggregateCounterWindow(authorised=True)
    assert allowed.sample(0, now=1)
    assert allowed.sample(1000, now=2)
    assert allowed.snapshot(now=2)["bits_per_s"] == 8000
    allowed.close()
    assert not allowed.sample(2000, now=3)
    assert allowed.snapshot(now=3) is None
    assert allowed._baseline is None and allowed._rate is None


def test_aggregate_counter_uses_elapsed_time_and_never_confirms_playback():
    from flow_ring import AggregateCounterWindow

    window = AggregateCounterWindow(authorised=True)
    assert window.sample(100, now=1)
    assert window.snapshot(now=1) is None
    assert not window.sample(200, now=1.1)
    assert window.sample(1_000_100, now=2)
    assert window.snapshot(now=2) == {"bits_per_s": 8_000_000,
                                      "provenance": "aggregate_counter",
                                      "playback_confirmed": False}
    assert window.sample(1_000_100, now=3)
    assert window.snapshot(now=3)["bits_per_s"] == 0


def test_aggregate_counter_reset_gap_and_stale_data_are_unknown():
    from flow_ring import AggregateCounterWindow, COUNTER_TTL_S

    window = AggregateCounterWindow(authorised=True)
    assert window.sample(1000, now=1)
    assert window.sample(2000, now=2)
    assert window.snapshot(now=2 + COUNTER_TTL_S) is None
    assert window.snapshot(now=1) is None
    assert window.sample(5, now=3)
    assert window.snapshot(now=3) is None
    assert window.sample(15, now=4)
    assert window.snapshot(now=4)["bits_per_s"] == 80
    assert window.sample(1000, now=4 + COUNTER_TTL_S)
    assert window.snapshot(now=4 + COUNTER_TTL_S) is None


def test_aggregate_counter_malformed_or_out_of_order_samples_do_not_poison_baseline():
    from flow_ring import AggregateCounterWindow, COUNTER_MAX

    window = AggregateCounterWindow(authorised=True)
    assert window.sample(100, now=1)
    for total, at in [(True, 2), (-1, 2), (COUNTER_MAX + 1, 2),
                      (100, float("nan")), (100, float("inf")),
                      (100, True), (100, 10**1000), (999, 1), (999, 0.5)]:
        assert not window.sample(total, now=at)
    assert window.sample(200, now=2)
    assert window.snapshot(now=2)["bits_per_s"] == 800
    for at in (float("nan"), float("inf"), True, 10**1000):
        assert window.snapshot(now=at) is None


def test_aggregate_counter_retains_only_latest_baseline_and_rate():
    from flow_ring import AggregateCounterWindow

    window = AggregateCounterWindow(authorised=True)
    for i in range(10000):
        assert window.sample(i * 1000, now=i)
    assert window._baseline == (9999, 9999000)
    assert window.snapshot(now=9999)["bits_per_s"] == 8000


def test_counter_registry_requires_both_consents_and_matching_capability():
    from flow_ring import AggregateCounterRegistry

    now = [1.0]
    registry = AggregateCounterRegistry(lambda: now[0])
    assert registry.enrol("tv", device_consent=True, network_consent=False) is None
    assert registry.enrol("tv", device_consent=False, network_consent=True) is None
    assert registry.enrol("tv", device_consent=1, network_consent=True) is None
    grant = registry.enrol("tv", device_consent=True, network_consent=True)
    other = registry.enrol("other", device_consent=True, network_consent=True)
    assert grant is not None and other is not None and grant is not other
    assert not registry.sample("other", grant, 100)
    assert not registry.sample("tv", other, 100)
    assert not registry.sample("tv", object(), 100)
    assert registry.sample("tv", grant, 100)
    now[0] += 1
    assert registry.sample("tv", grant, 1100)
    assert registry.snapshot("tv") == {"bits_per_s": 8000,
                                       "provenance": "aggregate_counter",
                                       "playback_confirmed": False}
    assert registry.snapshot("other") is None


def test_counter_registry_rotation_and_revocation_fence_late_reports():
    from flow_ring import AggregateCounterRegistry

    now = [1.0]
    registry = AggregateCounterRegistry(lambda: now[0])
    first = registry.enrol("tv", device_consent=True, network_consent=True)
    assert registry.sample("tv", first, 100)
    now[0] += 1
    assert registry.sample("tv", first, 1100)
    second = registry.enrol("tv", device_consent=True, network_consent=True)
    assert second is not None and second is not first
    assert registry.snapshot("tv") is None
    assert not registry.sample("tv", first, 1200)
    assert registry.sample("tv", second, 500)
    now[0] += 1
    assert registry.sample("tv", second, 1500)
    registry.revoke("tv")
    assert registry.snapshot("tv") is None
    assert not registry.sample("tv", second, 1600)
    assert "tv" not in registry._grants


def test_counter_registry_expiry_does_not_renew_on_activity():
    from flow_ring import AggregateCounterRegistry, COUNTER_GRANT_TTL_S

    now = [1.0]
    registry = AggregateCounterRegistry(lambda: now[0])
    grant = registry.enrol("tv", device_consent=True, network_consent=True)
    now[0] += COUNTER_GRANT_TTL_S - 2
    assert registry.sample("tv", grant, 100)
    now[0] += 1
    assert registry.sample("tv", grant, 1100)
    assert registry.snapshot("tv")["bits_per_s"] == 8000
    now[0] += 1
    assert registry.snapshot("tv") is None
    assert not registry.sample("tv", grant, 1200)
    assert not registry._grants


def test_counter_registry_fixed_capacity_prunes_and_shutdown_is_final():
    from flow_ring import AggregateCounterRegistry, COUNTER_GRANT_TTL_S, MAX_COUNTER_SOURCES

    now = [1.0]
    registry = AggregateCounterRegistry(lambda: now[0])
    for index in range(MAX_COUNTER_SOURCES):
        assert registry.enrol(str(index), device_consent=True, network_consent=True) is not None
    assert registry.enrol("extra", device_consent=True, network_consent=True) is None
    assert len(registry._grants) == MAX_COUNTER_SOURCES
    now[0] += COUNTER_GRANT_TTL_S
    registry.prune()
    assert not registry._grants
    grant = registry.enrol("extra", device_consent=True, network_consent=True)
    assert grant is not None
    registry.close()
    assert registry.enrol("new", device_consent=True, network_consent=True) is None
    assert not registry.sample("extra", grant, 100)
    assert registry.snapshot("extra") is None and not registry._grants


def test_counter_registry_denial_and_clock_rollback_fail_closed():
    from flow_ring import AggregateCounterRegistry

    now = [10.0]
    registry = AggregateCounterRegistry(lambda: now[0])
    grant = registry.enrol("tv", device_consent=True, network_consent=True)
    assert registry.sample("tv", grant, 100)
    assert registry.enrol("tv", device_consent=False, network_consent=True) is None
    assert not registry.sample("tv", grant, 200)
    grant = registry.enrol("tv", device_consent=True, network_consent=True)
    now[0] = 9.0
    assert not registry.sample("tv", grant, 300)
    assert registry.snapshot("tv") is None and not registry._grants
    now[0] = float("nan")
    assert registry.enrol("tv", device_consent=True, network_consent=True) is None
    for bad in ("", "\n", "x" * 129, None, []):
        assert registry.enrol(bad, device_consent=True, network_consent=True) is None
        assert not registry.sample(bad, grant, 1)
        assert registry.snapshot(bad) is None
        registry.revoke(bad)
