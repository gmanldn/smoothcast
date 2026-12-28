"""Malformed receiver samples must not corrupt playback timing (#9749)."""
import pytest

from position_tracker import PositionTracker


BAD = [True, False, "20", None, 10**400, float("nan"), float("inf"), -1]
IDS = ["true", "false", "text", "missing", "overflow", "nan", "inf", "negative"]


@pytest.mark.parametrize("bad", BAD, ids=IDS)
def test_bad_current_sample_is_atomic(bad):
    now = [100.0]
    tracker = PositionTracker(clock=lambda: now[0])
    tracker.start(0, 600, rate=2)
    tracker.device_update(120, 600)
    now[0] += 5
    tracker.device_update(bad, 300, 1)
    assert tracker.value() == 130
    assert tracker.duration == 600
    assert tracker.rate == 2


@pytest.mark.parametrize("bad", BAD + [0], ids=IDS + ["zero"])
def test_bad_optional_metadata_keeps_previous_values(bad):
    tracker = PositionTracker(clock=lambda: 100.0)
    tracker.start(0, 600, rate=2)
    tracker.device_update(120, bad, bad)
    assert tracker.value() == 120
    assert tracker.duration == 600
    assert tracker.rate == 2


@pytest.mark.parametrize("bad", BAD, ids=IDS)
def test_bad_initial_values_use_existing_fallbacks(bad):
    tracker = PositionTracker(clock=lambda: 100.0)
    tracker.start(bad, bad, rate=bad)
    assert tracker.value() == 0
    assert tracker.duration == 0
    assert tracker.rate == 1


def test_valid_zero_and_pause_resume_keep_source_time():
    now = [100.0]
    tracker = PositionTracker(clock=lambda: now[0])
    tracker.start(100, 600, rate=2)
    tracker.device_update(0, 300, 0.5)
    now[0] += 10
    assert tracker.value() == 5
    tracker.set_state(False)
    now[0] += 20
    assert tracker.value() == 5
    tracker.set_state(True)
    now[0] += 10
    assert tracker.value() == 10
    tracker.device_update(25, 400, 0.01)
    assert tracker.value() == 25
    assert tracker.duration == 400
    assert tracker.rate == 0.05
