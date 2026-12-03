"""Anti-oscillation boundaries for the adaptive bitrate controller (SC-022)."""
from __future__ import annotations

import pytest

from bitrate_controller import (COOLDOWN_S, HEADROOM, HIGH_BUFFER_S, LOW_BUFFER_S, SAFETY,
                                UP_SAMPLES, Controller, Decision)

LADDER = [1000, 2000, 4000, 8000]


@pytest.mark.parametrize("ladder", [[], [2, 1], [1, 3, 2]])
def test_invalid_ladders_rejected(ladder):
    with pytest.raises(ValueError):
        Controller(ladder)


@pytest.mark.parametrize("start, expected", [(-3, 0), (0, 0), (2, 2), (3, 3), (99, 3)])
def test_initial_rung_is_clamped(start, expected):
    assert Controller(LADDER, rung=start).rung == expected


def test_equal_rungs_allowed_and_single_rung_always_holds():
    c = Controller([500, 500])
    assert c.observe(10 ** 9, 100, 0).rung in (0, 1)
    solo = Controller([500])
    for _ in range(10):
        assert solo.observe(0, 0, 0) == Decision(0, False, "holding")


def test_bottom_rung_never_steps_down_even_when_starved():
    c = Controller(LADDER)
    assert c.observe(0, 0, 0) == Decision(0, False, "holding")


def test_low_buffer_boundary_is_exclusive():
    c = Controller(LADDER, rung=1)
    assert c.observe(10 ** 6, LOW_BUFFER_S, 0).change is False
    assert c.observe(10 ** 6, LOW_BUFFER_S - 0.01, 1) == Decision(0, True, "network or buffer too low")


def test_throughput_hold_boundary_is_exclusive():
    cur = LADDER[2]
    held = Controller(LADDER, rung=2).observe(cur / SAFETY, 8, 0)
    assert held.change is False and held.rung == 2
    dropped = Controller(LADDER, rung=2).observe(cur / SAFETY - 1, 8, 0)
    assert dropped.change and dropped.rung < 2


def test_step_down_skips_rungs_the_measurement_cannot_support():
    c = Controller(LADDER, rung=3)
    d = c.observe(1500, 8, 5)  # supports only the 1000 rung (1000*1.1 <= 1500 < 2000*1.1)
    assert d.rung == 0 and d.change


def test_step_down_is_at_least_one_rung_even_if_target_looks_supported():
    c = Controller(LADDER, rung=3)
    d = c.observe(8000 / SAFETY - 1, 1.0, 0)  # low buffer; 4000*1.1 fits, so rung 2
    assert d.rung == 2


def _good(c, t, n=UP_SAMPLES):
    out = None
    for i in range(n):
        out = c.observe(LADDER[c.rung + 1] * HEADROOM, HIGH_BUFFER_S, t + i)
    return out


def test_step_up_needs_consecutive_samples_cooldown_and_moves_one_rung():
    c = Controller(LADDER)
    for i in range(UP_SAMPLES - 1):
        assert c.observe(10 ** 6, HIGH_BUFFER_S, 1000 + i).change is False
    d = c.observe(10 ** 6, HIGH_BUFFER_S, 1010)
    assert d == Decision(1, True, "sustained headroom")  # one rung only, despite huge headroom


def test_headroom_exact_threshold_counts_and_just_below_does_not():
    c = Controller(LADDER)
    need = LADDER[1] * HEADROOM
    for i in range(UP_SAMPLES):
        d = c.observe(need - 0.01, HIGH_BUFFER_S, 1000 + i)
    assert d.change is False
    for i in range(UP_SAMPLES):
        d = c.observe(need, HIGH_BUFFER_S, 2000 + i)
    assert d.change is True


def test_a_single_bad_sample_resets_the_streak():
    c = Controller(LADDER)
    for i in range(UP_SAMPLES - 1):
        c.observe(10 ** 6, HIGH_BUFFER_S, 1000 + i)
    c.observe(10 ** 6, HIGH_BUFFER_S - 0.1, 1100)  # buffer not high enough
    assert c.observe(10 ** 6, HIGH_BUFFER_S, 1101).change is False


def test_cooldown_blocks_up_after_a_change_and_streak_resets_on_move():
    c = Controller(LADDER, rung=2)
    c.observe(0, 0, 100)                              # step down at t=100
    assert c.rung < 2
    low = c.rung
    for i in range(UP_SAMPLES + 3):
        d = c.observe(10 ** 6, HIGH_BUFFER_S, 100 + COOLDOWN_S - 5 + i * 0.1)
    assert d.change is False and c.rung == low        # inside cooldown
    d = c.observe(10 ** 6, HIGH_BUFFER_S, 100 + COOLDOWN_S)
    assert d.change is True and c.rung == low + 1


def test_top_rung_never_steps_up():
    c = Controller(LADDER, rung=3)
    for i in range(20):
        assert c.observe(10 ** 9, 100, 1000 + i) == Decision(3, False, "holding")


def test_move_to_same_rung_is_a_hold_and_clears_streak():
    c = Controller(LADDER)
    c._good = 3
    assert c._move(0, 5, "x") == Decision(0, False, "holding")
    assert c._good == 0 and c._last_change < 0
