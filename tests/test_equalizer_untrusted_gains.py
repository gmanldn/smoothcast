"""Stored equaliser gains are untrusted: any malformed curve is flat, never an exception."""
import math

import pytest

import equalizer

FLAT = equalizer.PRESETS[equalizer.DEFAULT][1]


@pytest.mark.parametrize("bad", [10**400, -(10**400), math.inf, -math.inf, math.nan, None, [1], "x", {}])
def test_one_bad_band_makes_the_whole_curve_flat(bad):
    curve = [3.0] * 9 + [bad]
    assert equalizer.clamp(curve) == FLAT
    assert equalizer.filter_args("custom", curve) == []


@pytest.mark.parametrize("junk", [None, 5, "abc", {"a": 1}, [1, 2, 3], 10**400])
def test_non_sequence_or_short_curve_is_flat(junk):
    assert equalizer.clamp(junk) == FLAT


def test_out_of_range_gain_is_clamped_not_flattened():
    assert equalizer.clamp([99.0] + [0.0] * 9)[0] == equalizer.MAX_GAIN_DB
