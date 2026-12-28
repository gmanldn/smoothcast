"""Encoder lead must be finite before it can prove buffer health (#9591)."""
import pytest

import headless_position


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: 100.0)
    clock = headless_position.StreamClock()
    clock.start(20.0, 100.0, speed=2.0)
    clock.observe({"player_state": "PLAYING", "current_time": 5.0}, True)
    assert clock.value() == 30.0
    return clock


@pytest.mark.parametrize("encoded", [
    float("nan"), float("inf"), -float("inf"), 10**400,
    None, True, "60", -1.0,
], ids=["nan", "positive-infinity", "negative-infinity", "oversized-int",
        "missing", "boolean", "string", "negative"])
def test_invalid_encoder_progress_is_not_healthy(clock, encoded):
    assert clock.starving(encoded)


@pytest.mark.parametrize(("encoded", "starving"), [
    (0, True), (10.99, True), (11, False), (60.0, False),
])
def test_finite_lead_uses_encoded_seconds_at_playback_speed(clock, encoded, starving):
    assert clock.starving(encoded) is starving


def test_buffering_and_unconfirmed_receivers_remain_starving(clock):
    clock.observe({"player_state": "BUFFERING", "current_time": 5.0}, True)
    assert clock.starving(60.0)
    clock.start(20.0, 100.0, confirmed=False)
    assert clock.starving(60.0)
