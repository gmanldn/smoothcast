"""Backoff and connection-state edge cases for the phone-remote link (#317)."""
from __future__ import annotations

import random

import pytest

import remote_link as rl


class Fixed:
    def __init__(self, v):
        self.v = v

    def random(self):
        return self.v


@pytest.mark.parametrize("failures, ceiling", [
    (-5, 1.0), (0, 1.0), (1, 2.0), (4, 16.0), (5, 30.0), (10, 30.0), (10 ** 6, 30.0),
])
def test_backoff_ceiling_and_jitter_bounds(failures, ceiling):
    assert rl.backoff(failures, Fixed(0.0)) == pytest.approx(ceiling * 0.5)
    assert rl.backoff(failures, Fixed(1.0)) == pytest.approx(ceiling)


def test_backoff_default_rng_stays_within_bounds():
    state = random.getstate()  # the default rng is the process-wide one: put it back afterwards
    random.seed(1)
    try:
        for n in range(12):
            assert 0.5 <= rl.backoff(n) <= rl.CAP_S
    finally:
        random.setstate(state)


def test_backoff_default_rng_test_does_not_reseed_the_process_rng():
    """Reseeding the global generator makes every later random draw in the run repeat."""
    random.seed()
    state = random.getstate()
    test_backoff_default_rng_stays_within_bounds()
    assert random.getstate() == state


def test_new_link_is_reconnecting_and_discards_commands():
    link = rl.Link()
    assert link.state == rl.RECONNECTING and not link.can_mutate()
    assert link.submit("play") is None
    assert link.label(0) == "Reconnecting…"


def test_snapshot_enables_controls_and_records_generation():
    link = rl.Link()
    link.failed()
    link.snapshot_ok(7, 100.0)
    assert link.state == rl.CONNECTED and link.failures == 0 and link.generation == 7
    assert link.submit("pause") == "pause"
    assert link.label(100) == "Connected"


def test_stale_boundary_is_strictly_greater():
    link = rl.Link()
    link.snapshot_ok(1, 0.0)
    link.tick(rl.STALE_AFTER_S)
    assert link.state == rl.CONNECTED
    link.tick(rl.STALE_AFTER_S + 0.01)
    assert link.state == rl.STALE and link.submit("x") is None
    assert link.label(20) == "Out of date · last confirmed 20s ago"


def test_tick_ignores_other_states_and_missing_confirmation():
    link = rl.Link()
    link.tick(10 ** 6)
    assert link.state == rl.RECONNECTING
    link.state = rl.CONNECTED  # connected without confirmation time
    link.tick(10 ** 6)
    assert link.state == rl.CONNECTED


def test_failures_escalate_to_unavailable_at_threshold():
    link = rl.Link()
    for _ in range(rl.GIVE_UP_AFTER - 1):
        link.failed(500)
    assert link.state == rl.RECONNECTING
    link.failed(None)
    assert link.state == rl.UNAVAILABLE
    assert link.label(0) == "Can't reach SmoothCast"  # never confirmed: no age suffix


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_expires_from_any_state(status):
    link = rl.Link()
    link.snapshot_ok(1, 0)
    link.failed(status)
    assert link.state == rl.EXPIRED and not link.can_mutate()


def test_expired_is_sticky_until_signed_in_again():
    link = rl.Link()
    link.failed(401)
    link.failed(500)
    link.snapshot_ok(2, 5.0)  # stale in-flight snapshot cannot restore permissions
    assert link.state == rl.EXPIRED and link.confirmed_at is None
    link.tick(100)
    assert link.state == rl.EXPIRED
    link.signed_in_again()
    assert link.state == rl.RECONNECTING and link.failures == 0
    link.snapshot_ok(3, 6.0)
    assert link.state == rl.CONNECTED


def test_label_age_never_negative_and_only_for_degraded_states():
    link = rl.Link()
    link.snapshot_ok(1, 50.0)
    link.failed(500)
    assert link.label(40.0) == "Reconnecting… · last confirmed 0s ago"
    link.failed(401)
    assert link.label(60.0) == "Sign in again"


def test_every_state_has_a_label():
    link = rl.Link()
    for state in (rl.CONNECTED, rl.STALE, rl.RECONNECTING, rl.EXPIRED, rl.UNAVAILABLE):
        link.state = state
        assert link.label(0).startswith(rl.LABELS[state])
