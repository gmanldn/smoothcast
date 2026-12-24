"""Protect full source-time progress when a resumed stream re-buffers."""
import pytest

import headless_position as hp


@pytest.mark.parametrize("rate", [0.5, 1.0, 2.0])
@pytest.mark.parametrize("placeholder", [0.0, 0.25, 2.0])
def test_rebuffer_reset_preserves_absolute_anchor(monkeypatch, rate, placeholder):
    now = [100.0]
    monkeypatch.setattr(hp.time, "monotonic", lambda: now[0])
    clock = hp.StreamClock()
    clock.start(1800.0, 7200.0, rate, confirmed=False)
    assert clock.display() == (1800.0, rate, "BUFFERING")
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    confirmed = 1800.0 + 60.0 * rate
    assert clock.value() == confirmed
    now[0] += 1
    for _ in range(3):
        clock.observe({"player_state": "BUFFERING", "current_time": placeholder}, True)
        assert clock.value() == confirmed
        assert clock.display() == (confirmed + rate, rate, "BUFFERING")
        assert clock.duration() == 7200.0
        now[0] += 1
    clock.observe({"player_state": "PLAYING", "current_time": 63.0}, True)
    assert clock.value() == 1800.0 + 63.0 * rate


@pytest.mark.parametrize("target", [0.0, 15.0])
def test_acknowledged_backward_seek_is_not_blocked(monkeypatch, target):
    monkeypatch.setattr(hp.time, "monotonic", lambda: 100.0)
    clock = hp.StreamClock()
    clock.start(0.0, 7200.0)
    clock.observe({"player_state": "PLAYING", "current_time": 600.0}, True)
    clock.transport("BUFFERING", target)
    clock.observe({"player_state": "BUFFERING", "current_time": target}, True)
    assert clock.value() == target
    assert clock.display() == (target, 1.0, "BUFFERING")
    assert clock.duration() == 7200.0


@pytest.mark.parametrize("state", ["PLAYING", "PAUSED", "BUFFERING"])
def test_negative_transport_clock_is_not_a_rewind(monkeypatch, state):
    monkeypatch.setattr(hp.time, "monotonic", lambda: 100.0)
    clock = hp.StreamClock()
    clock.start(1800.0, 7200.0)
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    clock.observe({"player_state": state, "current_time": -2.0}, True)
    assert clock.value() == 1860.0
    assert clock.display() == (1860.0, 1.0, state)


def test_new_stream_offset_and_duration_replace_previous_timeline(monkeypatch):
    monkeypatch.setattr(hp.time, "monotonic", lambda: 100.0)
    clock = hp.StreamClock()
    clock.start(1800.0, 7200.0)
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    clock.start(0.0, 5400.0, confirmed=False)
    assert clock.value() == 0.0
    assert clock.display() == (0.0, 1.0, "BUFFERING")
    assert clock.duration() == 5400.0


def test_confirmed_samples_correct_the_estimate_in_both_directions_within_the_length(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(hp.time, "monotonic", lambda: now[0])
    clock = hp.StreamClock()
    clock.start(1800.0, 7200.0)
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    now[0] += 10
    assert clock.display()[0] == 1870.0
    clock.observe({"player_state": "PLAYING", "current_time": 68.0}, True)  # receiver is behind
    assert clock.display()[0] == 1868.0
    clock.observe({"player_state": "PLAYING", "current_time": 75.0}, True)  # receiver is ahead
    assert clock.display()[0] == 1875.0
    now[0] += 10_000
    assert clock.display()[0] == clock.duration() == 7200.0
