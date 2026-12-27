"""Source seek coordinates must not corrupt the receiver clock (#9613)."""
from types import SimpleNamespace

import pytest

import headless_position


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(headless_position, "time", SimpleNamespace(monotonic=lambda: 100.0))
    clock = headless_position.StreamClock()
    clock.start(0, 600)
    clock.transport("PLAYING", 120)
    return clock


@pytest.mark.parametrize("position", [
    float("nan"), float("inf"), -float("inf"), 10**400,
    True, "120", -1, None,
], ids=["nan", "positive-infinity", "negative-infinity", "oversized-int",
        "boolean", "string", "negative", "missing"])
def test_bad_acknowledged_position_keeps_confirmed_source_time(clock, position):
    clock.transport("PAUSED", position)
    assert clock.value() == 120
    assert clock.display() == (120, 1.0, "PAUSED")


@pytest.mark.parametrize("position", [
    float("nan"), float("inf"), -float("inf"), 10**400,
    True, "120", -1, None,
], ids=["nan", "positive-infinity", "negative-infinity", "oversized-int",
        "boolean", "string", "negative", "missing"])
def test_bad_source_coordinate_cannot_become_receiver_seek(clock, position):
    assert clock.stream_time(position) is None


def test_inverse_conversion_overflow_is_not_a_receiver_seek(clock):
    clock.start(0, 600, speed=1e-308)
    assert clock.stream_time(10) is None


def test_finite_seeks_preserve_offset_speed_and_zero(clock):
    clock.start(40, 600, speed=2)
    assert clock.stream_time(39) is None
    assert clock.stream_time(40) == 0
    assert clock.stream_time(60) == 10
    clock.transport("PAUSED", 0)
    assert clock.value() == 0
    clock.transport("PAUSED", 700)
    assert clock.value() == 600


def test_native_seek_is_not_clamped_to_unconfirmed_advert_length(clock):
    clock.start(0, 30)
    clock.native_player()
    clock.transport("PLAYING", 120)
    assert clock.value() == 120
    clock.note_length(600)
    clock.transport("PLAYING", 700)
    assert clock.value() == 600
