"""Malformed HLS timing must not become a false source position (#9604)."""
import pytest

from playback_state import absolute_encoded_position


@pytest.mark.parametrize(("offset", "elapsed", "duration", "speed"), [
    (0, 1e308, 0, 2),
    (0, 1e308, 600, 2),
    (1e308, 1e308, 0, 1),
    (1e308, 1e308, 600, 1),
    (10**400, 1, 0, 1),
    (0, 10**400, 0, 1),
    (0, 1, 10**400, 1),
    (0, 1, 0, 10**400),
], ids=["product-unknown", "product-known", "sum-unknown", "sum-known",
        "oversized-offset", "oversized-elapsed", "oversized-duration", "oversized-speed"])
def test_timeline_overflow_is_unknown(offset, elapsed, duration, speed):
    assert absolute_encoded_position(offset, elapsed, duration, speed) is None


@pytest.mark.parametrize(("offset", "elapsed", "duration", "speed", "expected"), [
    (45, 10, 120, 2, 65),
    (45, 10, 120, 0.5, 50),
    (90, 20, 120, 2, 120),
    (45, 0, 0, 1, 45),
    (45, -1, 0, 1, 45),
    (45, None, 120, 1, None),
    (45, 10, 120, 0, None),
    (float("nan"), 10, float("inf"), 2, 20),
])
def test_valid_timeline_and_existing_fallbacks(offset, elapsed, duration, speed, expected):
    assert absolute_encoded_position(offset, elapsed, duration, speed) == expected
