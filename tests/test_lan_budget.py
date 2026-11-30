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
