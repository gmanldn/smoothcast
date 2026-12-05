"""Reproduce receiver rebuffer zero placeholders without real hardware."""
import pytest
import headless_position


def test_rebuffer_zero_samples_do_not_rewind_confirmed_source_position(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: now[0])
    clock = headless_position.StreamClock()
    clock.start(30.0, 600.0)
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    assert clock.value() == 90.0
    for _ in range(5):
        now[0] += 1
        clock.observe({"player_state": "BUFFERING", "current_time": 0.0}, True)
        assert clock.value() == 90.0
        position, _, state = clock.display()
        assert position == pytest.approx(91.0)
        assert state == "BUFFERING"
    clock.observe({"player_state": "PLAYING", "current_time": 63.0}, True)
    assert clock.value() == 93.0
    assert clock.display()[0] == pytest.approx(93.0)


def test_explicit_seek_to_start_is_not_suppressed(monkeypatch):
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: 100.0)
    clock = headless_position.StreamClock()
    clock.start(0.0, 600.0)
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    clock.transport("BUFFERING", 0.0)
    clock.observe({"player_state": "BUFFERING", "current_time": 0.0}, True)
    assert clock.value() == 0.0
    assert clock.display()[0] == 0.0
