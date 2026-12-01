"""Pure per-peer transfer budget (#1243 slice 1)."""
from __future__ import annotations

import pytest

from lan_budget import DEFAULT_CEILING_BPS, DEFAULT_FLOOR_BPS, PeerBudget, Signals


def window(*, elapsed=0.1, delivered=10_000_000, rtt=None,
           buffer_healthy=True, missed=False):
    return Signals(elapsed, delivered, rtt, buffer_healthy, missed)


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
    assert budget.observe(window(elapsed=0.025, delivered=500)) == 1000
    assert budget.observe(window(elapsed=0.025, delivered=0)) > 1000
    assert budget.state == "healthy"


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


class CreditClock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def clock(self):
        return self.now

    def sleep(self, delay):
        assert 0 < delay <= 0.05
        self.waits.append(delay)
        self.now += delay


def test_shared_credit_accounts_for_all_worker_grants():
    from lan_budget import SharedCredit

    clock = CreditClock()
    bucket = SharedCredit(1000, burst_bytes=100, clock=clock.clock, sleep=clock.sleep)
    grants = [bucket.admit(100, lambda: False) for _ in range(20)]
    assert all(0 < grant <= 100 for grant in grants)
    assert sum(grants) <= clock.now * 1000 + 1e-6
    assert clock.waits


def test_idle_credit_is_bounded_and_congestion_discards_old_burst():
    from lan_budget import SharedCredit

    clock = CreditClock()
    bucket = SharedCredit(1000, burst_bytes=100, clock=clock.clock, sleep=clock.sleep)
    clock.now = 100.0
    assert bucket.admit(10000, lambda: False) == 100
    clock.now += 10
    bucket.set_rate(100)
    start = clock.now
    grant = bucket.admit(100, lambda: False)
    assert grant <= (clock.now - start) * 100 + 1e-6
    assert clock.now > start


def test_credit_wait_is_cancellable_without_holding_lock():
    from lan_budget import SharedCredit

    clock = CreditClock()
    bucket = SharedCredit(1000, clock=clock.clock, sleep=clock.sleep)
    assert bucket.admit(100, lambda: bool(clock.waits)) == 0
    assert len(clock.waits) == 1
    bucket.set_rate(2000)
    assert bucket.admit(10, lambda: False) == 10


@pytest.mark.parametrize("rate", [0, -1, True, 1.5, DEFAULT_CEILING_BPS + 1])
def test_invalid_credit_rates_are_rejected(rate):
    from lan_budget import SharedCredit

    with pytest.raises(ValueError):
        SharedCredit(rate)
    bucket = SharedCredit(1000)
    with pytest.raises(ValueError):
        bucket.set_rate(rate)
