"""#7039: oversized integers in receiver or peer status are ignored, never raised."""
from __future__ import annotations

import pytest

import headless_external
import portal


@pytest.mark.parametrize("value", [10**400, -(10**400), 2**1024])
def test_reported_seconds_ignores_integers_too_large_for_a_float(value):
    assert headless_external._reported_seconds(value) is None


def test_reported_seconds_still_reads_ordinary_numbers():
    assert headless_external._reported_seconds(12) == 12.0
    assert headless_external._reported_seconds(1.5) == 1.5


@pytest.mark.parametrize("position", [10**400, -(10**400)])
def test_playhead_motion_ignores_a_huge_integer_position(position):
    assert portal._playhead_motion({"position": position, "state": "PLAYING"}, 1.0) is None
