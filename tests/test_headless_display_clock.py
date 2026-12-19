"""No receiver or network: display projection never changes recovery's confirmed clock."""
import pytest

import headless_position


def test_repeated_cached_sample_does_not_reset_display(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: now[0])
    clock = headless_position.StreamClock()
    clock.start(10, 100, 2)
    sample = {"current_time": 5, "player_state": "PLAYING"}
    clock.observe(sample, True)
    assert clock.display() == (20, 2, "PLAYING")
    now[0] += 3
    clock.observe(sample, True)
    assert clock.display() == (26, 2, "PLAYING")
    assert clock.value() == 20
    clock.observe({"current_time": 8, "player_state": "BUFFERING"}, True)
    now[0] += 5
    assert clock.display() == (26, 2, "BUFFERING")
    clock.transport("PLAYING", 40)
    now[0] += 2
    assert clock.display() == (44, 2, "PLAYING")
    clock.transport("PAUSED")
    now[0] += 2
    assert clock.display() == (44, 2, "PAUSED")
    clock.transport("PLAYING", 99)
    now[0] += 2
    assert clock.display() == (100, 2, "PLAYING")
    clock.clear()
    assert clock.display()[0] is None and clock.value() is None


def test_legacy_active_sample_updates_confirmed_position(monkeypatch):
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: 10.0)
    clock = headless_position.StreamClock()
    clock.start(10, 100, 1)
    clock.observe({"current_time": 15}, True)
    assert clock.value() == pytest.approx(25)
    clock.observe({"current_time": 0}, False)
    assert clock.value() == pytest.approx(25)


def test_unconfirmed_load_clock_stays_at_offset_until_exact_receiver_sample(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: now[0])
    clock = headless_position.StreamClock()
    clock.start(10, 100, confirmed=False)
    now[0] += 15
    assert clock.display() == (10, 1, "BUFFERING")
    clock.observe({"current_time": 0, "player_state": "BUFFERING"}, True)
    now[0] += 5
    assert clock.display() == (10, 1, "BUFFERING")
    clock.observe({"current_time": 0.5, "player_state": "PLAYING"}, True)
    now[0] += 1
    assert clock.display() == (11.5, 1, "PLAYING")
