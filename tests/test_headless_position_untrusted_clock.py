"""A receiver-reported clock is untrusted: junk never raises or moves the stream clock."""
import math

import pytest

import headless_position as hp


def _clock():
    clock = hp.StreamClock()
    clock.start(10.0, 100.0)
    return clock


@pytest.mark.parametrize("junk", [10**400, -(10**400), math.nan, math.inf, -math.inf,
                                  True, "12", None, [3], {"a": 1}])
def test_junk_current_time_keeps_last_good_position(junk):
    clock = _clock()
    clock.observe({"current_time": 5, "player_state": "PLAYING"}, True)
    good = clock.value()
    clock.observe({"current_time": junk, "player_state": "PLAYING"}, True)
    assert clock.value() == good


def test_huge_integer_current_time_does_not_raise_on_a_fresh_stream():
    clock = _clock()
    clock.observe({"current_time": 10**400, "player_state": "PLAYING"}, True)
    assert clock.value() == 10.0
