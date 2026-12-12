"""Boundary pins for the pure reconnect-backoff and early-cast policies.

Both are one-comparison decisions (when to retry, when a half-uploaded file may start
casting); each assertion sits on the edge a one-token change would move.
"""
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cast_reconnect_backoff import Backoff  # noqa: E402
from early_cast_policy import CAP_BYTES, FLOOR_BYTES, MIB, decide  # noqa: E402


class Zero:
    def random(self):
        return 0.0


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_the_boundary_settings_are_valid():
    Backoff(factor=1.0)                       # constant delay is allowed
    Backoff(base=5.0, cap=5.0)                # cap equal to base is allowed
    Backoff(jitter=1.0)                       # full jitter is allowed
    Backoff(stable_after=0.0)                 # an immediately stable link is allowed
    for bad in ({"base": 0}, {"factor": 0.99}, {"cap": 0.5}, {"jitter": -0.1},
                {"jitter": 1.01}, {"stable_after": -1}):
        with pytest.raises(ValueError):
            Backoff(**bad)


def test_a_link_stable_for_exactly_the_window_resets_the_sequence():
    clock = Clock()
    b = Backoff(base=1.0, factor=2.0, cap=60.0, jitter=0.0, stable_after=30.0, clock=clock, rng=Zero())
    assert [b.next_delay(), b.next_delay()] == [1.0, 2.0]
    b.connected()
    clock.now = 30.0                          # exactly stable_after: counts as stable
    assert b.next_delay() == 1.0
    b.connected()
    clock.now = 59.9                          # one flap shorter than the window: history kept
    assert b.next_delay() == 2.0


def test_one_stable_reset_does_not_keep_resetting():
    clock = Clock()
    b = Backoff(base=1.0, factor=2.0, jitter=0.0, stable_after=30.0, clock=clock, rng=Zero())
    b.next_delay()
    b.connected()
    clock.now = 100.0
    assert [b.next_delay(), b.next_delay(), b.next_delay()] == [1.0, 2.0, 4.0]


# Early cast: 100-byte file has a 50-byte floor; the soft cap is far above it.
def test_below_the_floor_is_not_invalid_and_a_one_byte_file_has_no_floor():
    assert decide(0, 100, 1e9).reason == "below_floor"
    assert decide(0, 1, 1e9).reason == "ok"


def test_the_smallest_usable_rate_is_accepted_and_junk_rates_are_not():
    assert decide(50, 100, 1.0, 8.0).reason == "ok"
    for junk in (0.5, math.nan, math.inf, -1.0, True, "9", None):
        assert decide(50, 100, junk, 8.0).reason == "no_rate", junk


def test_the_start_threshold_is_the_required_rate_exactly():
    # 50% left * (8 Mbit/s = 1 MB/s) * 1.5 safety = 750000 B/s
    assert decide(50, 100, 750000.0).start is True and decide(50, 100, 750000.0).reason == "ok"
    assert decide(50, 100, 749999.0).start is False and decide(50, 100, 749999.0).reason == "too_slow"


def test_at_the_soft_cap_the_margin_drops_to_one_but_not_below():
    # floor == cap == 50 bytes: 50% left * 1 MB/s * margin 1.0 = 500000 B/s
    assert decide(50, 100, 500000.0, floor=50, cap=50).reason == "ok"
    assert decide(50, 100, 499999.0, floor=50, cap=50).reason == "too_slow"


def test_the_default_floor_and_cap_sit_where_documented():
    big = 1024 * MIB
    assert (FLOOR_BYTES, CAP_BYTES) == (16 * MIB, 64 * MIB)
    assert decide(16 * MIB - 1, big, 1e9).reason == "below_floor"
    assert decide(16 * MIB, big, 1e9).reason == "ok"
    # 93.75% left * 1 MB/s: 937500 with margin 1.0, 1406250 with 1.5; rate between the two.
    assert decide(64 * MIB, big, 1_000_000.0).reason == "ok"
    assert decide(64 * MIB - 1, big, 1_000_000.0).reason == "too_slow"


def test_a_zero_bitrate_is_unknown_not_free():
    assert decide(50, 100, 1.0, bitrate_bps=0).reason == "too_slow"
    assert decide(50, 100, 1.0, bitrate_bps=True).reason == "too_slow"
