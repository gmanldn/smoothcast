"""Pure per-peer transfer budget (#1243 slice 1)."""
from __future__ import annotations

import pytest

from lan_budget import (DEFAULT_CEILING_BPS, DEFAULT_FLOOR_BPS, CreditBucket,
                        PeerBudget, SharedBudget, Signals)


def window(*, elapsed=0.1, delivered=10_000_000, rtt=None,
           buffer_healthy=True, missed=False):
    return Signals(elapsed, delivered, rtt, buffer_healthy, missed)


class FakeClock:
    """Deterministic monotonic clock whose ``sleep`` advances it by the span."""

    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


def test_a_peer_without_measurement_stays_at_the_reserve():
    budget = PeerBudget()
    assert budget.rate_bps == DEFAULT_FLOOR_BPS
    assert budget.observe(window(delivered=0)) == DEFAULT_FLOOR_BPS
    assert budget.state == "unknown"


def test_healthy_windows_increase_cautiously_up_to_the_ceiling():
    budget = PeerBudget(floor_bps=1000, ceiling_bps=1300, increase_divisor=4)
    budget.observe(window(rtt=0.01))
    assert budget.state == "healthy"
    previous = budget.rate_bps
    for _ in range(50):
        budget.observe(window(rtt=0.01))
        assert budget.rate_bps >= previous
        previous = budget.rate_bps
    assert budget.rate_bps == 1300                       # clamped at the ceiling


def test_rtt_above_the_baseline_is_congestion_and_decreases():
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(5):
        budget.observe(window(rtt=0.02))                 # establish a healthy baseline
    healthy = budget.rate_bps
    budget.observe(window(rtt=0.5))                      # far above baseline
    assert budget.state == "congested"
    assert budget.rate_bps < healthy


@pytest.mark.parametrize("missed,healthy", [(True, True), (False, False)])
def test_unhealthy_signals_decrease_and_never_starve(missed, healthy):
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    budget.observe(window(rtt=0.01))
    budget.observe(window(rtt=0.01))
    before = budget.rate_bps
    budget.observe(window(missed=missed, buffer_healthy=healthy))
    assert budget.state == "unhealthy"
    assert budget.rate_bps < before
    for _ in range(100):
        budget.observe(window(missed=True))
    assert budget.rate_bps == 1000                       # reserve floor, never zero


def test_sampling_frequency_is_bounded():
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(49):                                  # 49 x 1 ms < MIN_SAMPLE_S
        assert budget.observe(window(elapsed=0.001, rtt=0.01)) == 1000
    assert budget.state == "unknown"                     # nothing decided yet
    assert budget.observe(window(elapsed=0.001, rtt=0.01)) > 1000   # decides once at 50 ms


def test_rate_is_always_within_bounds():
    budget = PeerBudget()
    for signals in (window(rtt=0.01), window(missed=True), window(rtt=5.0),
                    window(delivered=0), window(rtt=0.001)):
        assert DEFAULT_FLOOR_BPS <= budget.observe(signals) <= DEFAULT_CEILING_BPS


@pytest.mark.parametrize("kwargs", [
    {"floor_bps": 0}, {"floor_bps": 200, "ceiling_bps": 100},
    {"increase_divisor": 0}, {"decrease_factor": 1.0}, {"decrease_factor": 0.0},
])
def test_invalid_bounds_raise(kwargs):
    with pytest.raises(ValueError):
        PeerBudget(**kwargs)


def test_max_min_share_splits_equally_until_demand_is_met():
    from lan_budget import max_min_share

    assert max_min_share({}, 1000) == {}
    assert max_min_share({"a": 0}, 1000) == {"a": 0}
    assert max_min_share({"a": 100, "b": 100}, 10) == {"a": 5, "b": 5}


def test_max_min_share_satisfies_small_demand_and_redistributes():
    from lan_budget import max_min_share

    result = max_min_share({"small": 3, "big": 100}, 10)
    assert result == {"small": 3, "big": 7}
    assert sum(result.values()) <= 10


def test_max_min_share_remainder_is_deterministic_and_bounded():
    from lan_budget import max_min_share

    assert max_min_share({"b": 3, "a": 3}, 5) == {"a": 3, "b": 2}   # sorted keys get the unit
    for ceiling in range(0, 40):
        result = max_min_share({"a": 7, "b": 5, "c": 100}, ceiling)
        assert sum(result.values()) <= ceiling
        assert result["a"] <= 7 and result["b"] <= 5 and result["c"] <= 100


@pytest.mark.parametrize("demands,ceiling", [
    ({"a": 1}, -1), ({"a": -1}, 10), ({"a": "x"}, 10), ({"a": 1}, 1.5),
])
def test_max_min_share_rejects_invalid_input(demands, ceiling):
    from lan_budget import max_min_share

    with pytest.raises(ValueError):
        max_min_share(demands, ceiling)


@pytest.mark.parametrize("early", [
    {"missed": True}, {"buffer_healthy": False},
])
def test_subsample_unhealthy_signal_survives_healthy_final_sample(early):
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(10):
        budget.observe(window(rtt=0.01))
    before = budget.rate_bps
    assert budget.observe(window(elapsed=0.025, **early)) == before
    assert budget.observe(window(elapsed=0.025)) < before
    assert budget.state == "unhealthy"


def test_subsample_rtt_spike_survives_healthy_final_sample():
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(10):
        budget.observe(window(rtt=0.01))
    before = budget.rate_bps
    assert budget.observe(window(elapsed=0.025, rtt=0.5)) == before
    assert budget.observe(window(elapsed=0.025, rtt=0.01)) < before
    assert budget.state == "congested"


def test_short_samples_contribute_delivered_bytes_to_one_decision():
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    assert budget.observe(window(elapsed=0.025, delivered=500, rtt=0.01)) == 1000
    assert budget.observe(window(elapsed=0.025, delivered=0)) > 1000
    assert budget.state == "healthy"


def test_delivered_bytes_without_control_rtt_never_probe_upward():
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(100):
        assert budget.observe(window(delivered=10_000)) == 1000
        assert budget.state == "unknown"


def test_brief_rtt_gap_holds_rate_and_stale_rtt_returns_to_floor():
    from lan_budget import STALE_SAMPLE_S

    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(20):
        budget.observe(window(rtt=0.01))
    before = budget.rate_bps
    assert before > 1000
    assert budget.observe(window(delivered=10_000)) == before
    assert budget.state == "unknown"
    assert budget.observe(window(elapsed=STALE_SAMPLE_S, delivered=500_000)) == 1000
    assert budget.state == "unknown"
    assert 1000 < budget.observe(window(rtt=0.01)) < before
    assert budget.state == "healthy"


def test_unhealthy_buffer_reduces_rate_even_when_rtt_is_missing():
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(20):
        budget.observe(window(rtt=0.01))
    before = budget.rate_bps
    assert budget.observe(window(buffer_healthy=False)) < before
    assert budget.state == "unhealthy"


def test_quiet_windows_never_increase_and_stale_measurements_expire():
    from lan_budget import STALE_SAMPLE_S

    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    for _ in range(10):
        budget.observe(window(rtt=0.01))
    before = budget.rate_bps
    assert budget.observe(window(delivered=0)) == before
    assert budget.state == "unknown"
    assert budget.observe(window(elapsed=STALE_SAMPLE_S, delivered=0)) == 1000
    assert budget.observe(window(rtt=0.2)) > 1000
    assert budget.state == "healthy"


@pytest.mark.parametrize("invalid", [
    {"elapsed": float("nan")}, {"elapsed": -0.1}, {"elapsed": float("inf")},
    {"elapsed": 0}, {"delivered": -1}, {"rtt": float("nan")}, {"rtt": -0.01},
])
def test_invalid_measurement_cannot_poison_next_window(invalid):
    budget = PeerBudget(floor_bps=1000, ceiling_bps=100_000)
    with pytest.raises(ValueError, match="invalid measurement"):
        budget.observe(window(**invalid))
    assert budget.observe(window(rtt=0.01)) > 1000


def bucket(clock, **kwargs):
    return CreditBucket(clock=clock.now, sleep=clock.sleep, **kwargs)


def test_credit_bucket_paces_grants_to_the_background_rate():
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, burst_bytes=100, poll_s=0.05)
    assert bucket_.admit(100, lambda: False) == 100
    assert clock.sleeps == [0.05, 0.05]            # 50 B per poll until a whole 100 B is ready
    assert bucket_.admit(100, lambda: False) == 100
    assert clock.sleeps == [0.05, 0.05, 0.05, 0.05]  # granted credit is not banked


def test_credit_bucket_reserve_is_withheld_from_background():
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, reserve_bps=400, burst_bytes=1000, poll_s=0.05)
    assert bucket_.rate_bps == 1000 and bucket_.reserve_bps == 400
    assert bucket_.background_bps == 600
    assert bucket_.admit(100, lambda: False) == 100
    assert clock.sleeps == [0.05, 0.05, 0.05, 0.05]  # 30 B per poll, slower than rate alone


def test_credit_bucket_grant_never_exceeds_request_or_burst():
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=10_000_000, burst_bytes=50, poll_s=0.05)
    assert 1 <= bucket_.admit(200, lambda: False) <= 50   # capped at one burst, below the request
    assert 1 <= bucket_.admit(50, lambda: False) <= 50


def test_credit_bucket_credit_is_bounded_after_a_long_idle():
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, burst_bytes=10, poll_s=0.05)
    clock.t += 100.0                              # a long idle cannot bank unbounded credit
    assert 1 <= bucket_.admit(1000, lambda: False) <= 10


def test_credit_bucket_cancellation_returns_zero_and_consumes_nothing():
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, burst_bytes=100, poll_s=0.05)
    assert bucket_.admit(100, lambda: True) == 0
    assert clock.sleeps == []                     # cancels before waiting

    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 2

    slow = bucket(clock, rate_bps=1, burst_bytes=100_000, poll_s=0.05)
    assert slow.admit(100_000, cancelled) == 0    # cancels mid-wait
    assert clock.sleeps == [0.05, 0.05]


@pytest.mark.parametrize("kwargs", [
    {"rate_bps": 0, "burst_bytes": 10},
    {"rate_bps": 1000, "burst_bytes": 0},
    {"rate_bps": 1000, "burst_bytes": 10, "reserve_bps": -1},
    {"rate_bps": 1000, "burst_bytes": 10, "reserve_bps": 1000},
    {"rate_bps": 1000, "burst_bytes": 10, "poll_s": 0},
    {"rate_bps": 1000.0, "burst_bytes": 10},
    {"rate_bps": 1000, "burst_bytes": 10.5},
])
def test_credit_bucket_invalid_bounds_raise(kwargs):
    clock = FakeClock()
    with pytest.raises(ValueError):
        bucket(clock, **kwargs)


@pytest.mark.parametrize("requested", [0, -1, True, 1.5, "x"])
def test_credit_bucket_rejects_invalid_request(requested):
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, burst_bytes=100)
    with pytest.raises(ValueError, match="invalid read request"):
        bucket_.admit(requested, lambda: False)


def test_credit_bucket_reports_reason_rate_reserve_and_eta():
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, reserve_bps=400, burst_bytes=100, poll_s=0.05)
    assert bucket_.status() == {
        "reason": "waiting", "bytes_per_s": 600, "reserve_bps": 400,
        "burst_bytes": 100, "credit_bytes": 0,
    }
    assert bucket_.eta_s(100) == pytest.approx(100 / 600)
    assert bucket_.eta_s(1000) == pytest.approx(100 / 600)   # capped at one burst
    clock.t += 0.2                                            # 120 B accrued, capped at the burst
    assert bucket_.status()["reason"] == "ready"
    assert bucket_.status()["credit_bytes"] == 100
    assert bucket_.eta_s(100) == 0.0


@pytest.mark.parametrize("requested", [0, -1, True, 1.5, "x"])
def test_credit_bucket_eta_rejects_invalid_request(requested):
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, burst_bytes=100)
    with pytest.raises(ValueError, match="invalid read request"):
        bucket_.eta_s(requested)


def shared(clock, **kwargs):
    return SharedBudget(clock=clock.now, sleep=clock.sleep, **kwargs)


def test_shared_budget_retunes_the_interface_credit_to_the_measured_rate():
    clock = FakeClock()
    budget_ = shared(clock, burst_bytes=1000, floor_bps=1000, ceiling_bps=100_000)
    assert budget_.rate_bps == 1000 and budget_.state == "unknown"
    rate = budget_.observe(window(delivered=1_000_000, rtt=0.01))
    assert rate > 1000 and budget_.rate_bps == rate
    assert budget_.status()["bytes_per_s"] == rate        # the shared credit follows the rate
    assert budget_.status()["state"] == "healthy"


def test_shared_budget_withholds_the_playback_reserve_from_the_shared_credit():
    clock = FakeClock()
    budget_ = shared(clock, burst_bytes=1000, reserve_bps=400, floor_bps=1000,
                     ceiling_bps=100_000)
    assert budget_.status()["reserve_bps"] == 400
    assert budget_.status()["bytes_per_s"] == budget_.rate_bps - 400


def test_shared_budget_admits_through_one_shared_credit():
    clock = FakeClock()
    budget_ = shared(clock, burst_bytes=100, floor_bps=1000, ceiling_bps=1000, poll_s=0.05)
    assert budget_.admit(100, lambda: False) == 100
    assert clock.sleeps == [0.05, 0.05]                   # 50 B per poll until a whole 100 B
    assert budget_.admit(100, lambda: True) == 0          # cancels before waiting


def test_shared_budget_rejects_a_reserve_at_or_above_the_floor():
    with pytest.raises(ValueError, match="reserve must be below the floor"):
        SharedBudget(burst_bytes=100, reserve_bps=1000, floor_bps=1000)


def test_credit_bucket_retune_preserves_credit_and_clamps_to_the_burst():
    clock = FakeClock()
    bucket_ = bucket(clock, rate_bps=1000, burst_bytes=100, poll_s=0.05)
    clock.t += 0.2                                        # bank a full burst
    bucket_.retune(500)
    assert bucket_.rate_bps == 500
    assert bucket_.status()["credit_bytes"] == 100        # banked credit survives a retune
    with pytest.raises(ValueError, match="invalid credit rate"):
        bucket_.retune(0)

