"""Reconnect backoff policy for the in-process Cast backend (#202): pure, clock and rng injected."""
import random

import pytest

from cast_reconnect_backoff import Backoff


class Fixed:
    """An rng returning a constant fraction, so jitter bounds are exact."""
    def __init__(self, value):
        self.value = value

    def random(self):
        return self.value


def delays(policy, n):
    return [policy.next_delay() for _ in range(n)]


def test_delays_grow_exponentially_then_cap():
    b = Backoff(base=1.0, factor=2.0, cap=10.0, jitter=0.0, rng=Fixed(0.5))
    assert delays(b, 6) == [1.0, 2.0, 4.0, 8.0, 10.0, 10.0]


def test_jitter_stays_within_its_band_and_never_exceeds_the_cap():
    for seed in range(200):
        b = Backoff(base=1.0, factor=2.0, cap=10.0, jitter=0.5, rng=random.Random(seed))
        for attempt, wait in enumerate(delays(b, 12)):
            nominal = min(10.0, 2.0 ** attempt)
            assert nominal * 0.5 <= wait <= min(10.0, nominal), (seed, attempt, wait)


def test_jitter_spreads_synchronised_clients():
    waits = {Backoff(base=1.0, jitter=0.5, rng=random.Random(s)).next_delay() for s in range(50)}
    assert len(waits) > 10


def test_success_after_stability_window_resets_the_sequence():
    now = [0.0]
    b = Backoff(base=1.0, factor=2.0, cap=60.0, jitter=0.0, stable_after=30.0, clock=lambda: now[0], rng=Fixed(0.5))
    assert delays(b, 3) == [1.0, 2.0, 4.0]
    b.connected()
    now[0] = 10.0          # dropped again before it proved stable: keep backing off
    assert b.next_delay() == 8.0
    b.connected()
    now[0] = 50.0          # stayed up 40 s: forgive the history
    assert b.next_delay() == 1.0


def test_flapping_connection_cannot_reset_the_backoff_by_connecting_briefly():
    now = [0.0]
    b = Backoff(base=1.0, factor=2.0, cap=60.0, jitter=0.0, stable_after=30.0, clock=lambda: now[0], rng=Fixed(0.5))
    seen = []
    for _ in range(5):
        seen.append(b.next_delay())
        b.connected()
        now[0] += 1.0
    assert seen == [1.0, 2.0, 4.0, 8.0, 16.0]


def test_huge_attempt_counts_do_not_overflow():
    b = Backoff(base=1.0, factor=2.0, cap=30.0, jitter=0.0, rng=Fixed(0.5))
    b.attempt = 10_000
    assert b.next_delay() == 30.0


@pytest.mark.parametrize("kwargs", [dict(base=0), dict(base=-1), dict(factor=0.9), dict(cap=0.5, base=1.0),
                                    dict(jitter=-0.1), dict(jitter=1.5), dict(stable_after=-1)])
def test_invalid_settings_are_refused(kwargs):
    with pytest.raises(ValueError):
        Backoff(**kwargs)
