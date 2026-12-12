"""Literal-value guards for the adaptive bitrate controller (#31).

The other controller tests import the tuning constants, so a changed constant
moved the test with it. These pin the behaviour at the documented thresholds
(headroom 1.4, safety 1.1, buffers 4 s and 12 s, cool-down 30 s, 4 samples).
"""
import dataclasses
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from bitrate_controller import Controller, Decision

TWO = [1000, 2500]


def _samples(c, throughput, buffer_s, n, start=100.0):
    return [c.observe(throughput, buffer_s, start + i) for i in range(n)]


def test_climb_needs_exactly_four_samples_at_the_headroom_threshold():
    c = Controller(TWO)
    first = _samples(c, 2500 * 1.4, 12.0, 4)
    assert [d.change for d in first] == [False, False, False, True] and c.rung == 1


@pytest.mark.parametrize("throughput", [3499, 3000])
def test_just_under_headroom_never_climbs(throughput):
    c = Controller(TWO)
    assert not any(d.change for d in _samples(c, throughput, 12.0, 20)) and c.rung == 0


def test_climb_to_the_last_rung_of_a_two_rung_ladder_is_allowed():
    c = Controller([1000, 2500])
    _samples(c, 99999, 30.0, 4)
    assert c.rung == 1


def test_high_buffer_threshold_is_twelve_seconds_inclusive():
    below = Controller(TWO)
    assert not any(d.change for d in _samples(below, 99999, 11.5, 20))
    at = Controller(TWO)
    assert _samples(at, 99999, 12.0, 4)[-1].change


def test_safety_margin_decides_hold_versus_step_down():
    hold = Controller(TWO, rung=1)
    assert not hold.observe(2273, 20.0, 0).change and hold.rung == 1
    down = Controller(TWO, rung=1)
    assert down.observe(2272, 20.0, 0).change and down.rung == 0


def test_low_buffer_threshold_is_four_seconds_exclusive():
    hold = Controller(TWO, rung=1)
    assert not hold.observe(99999, 4.0, 0).change
    down = Controller(TWO, rung=1)
    assert down.observe(99999, 3.7, 0).change and down.rung == 0


def test_cooldown_is_thirty_seconds_after_a_change():
    c = Controller([1000, 2500, 5000], rung=0)
    assert _samples(c, 99999, 30.0, 4, start=1000.0)[-1].change
    for t in (1005.0, 1010.0, 1015.0, 1032.5):
        assert not c.observe(99999, 30.0, t).change
    # the streak kept counting while blocked, so the first allowed instant climbs
    assert c.observe(99999, 30.0, 1033.0).change and c.rung == 2   # exactly 30 s after the change at 1003


def test_step_down_keeps_a_rung_whose_safety_adjusted_rate_equals_the_throughput():
    c = Controller([1000, 2000, 5000], rung=2)
    d = c.observe(2000 * 1.1, 2.0, 0)
    assert d.change and c.rung == 1


def test_step_down_skips_a_rung_just_over_the_throughput():
    c = Controller([1000, 2000, 5000], rung=2)
    c.observe(2000 * 1.1 - 1, 2.0, 0)
    assert c.rung == 0


def test_a_decision_is_immutable():
    d = Decision(0, False, "holding")
    with pytest.raises(dataclasses.FrozenInstanceError):
        d.rung = 3


def test_a_starved_link_steps_down_to_the_bottom_rung_without_leaving_the_ladder():
    c = Controller([1000, 2000, 5000], rung=2)
    assert c.observe(1, 20.0, 0).change and c.rung == 0
