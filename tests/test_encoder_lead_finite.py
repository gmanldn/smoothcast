"""Encoder lead must be finite before it can prove buffer health (#9591)."""
from types import SimpleNamespace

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


# -- a Cast TV reports only changes: its last report may be from the first second (#9085) --
@pytest.fixture
def now(monkeypatch):
    value = [100.0]
    monkeypatch.setattr(headless_position, "time", SimpleNamespace(monotonic=lambda: value[0]))
    return value


def started(speed=1.0, seconds=0.5, state="PLAYING"):
    """A stream resumed at 600 s whose TV has reported once, at its very start."""
    clock = headless_position.StreamClock()
    clock.start(600.0, 7200.0, speed, confirmed=False)
    clock.observe({"player_state": state, "current_time": seconds, "status_stamp": 1.0}, True)
    return clock


@pytest.mark.parametrize("speed", [0.5, 1.0, 2.0])
def test_a_steady_tv_that_last_reported_at_the_start_starves_only_when_its_lead_goes(now, speed):
    clock = started(speed)
    now[0] += 1200.0
    assert not clock.starving(1300.0)  # about 100 stream seconds in hand
    clock.observe({"player_state": "PLAYING", "current_time": 0.5, "status_stamp": 1.0}, True)
    assert not clock.starving(1300.0)  # the same report delivered again says nothing new
    assert not clock.starving(1206.6)
    assert clock.starving(1206.4)  # under STARVE_LEAD: caught at once, with no new report
    clock.observe({"player_state": "BUFFERING", "current_time": 0.0, "status_stamp": 2.0}, True)
    assert clock.starving(1300.0)  # and the moment the TV says it ran dry


def test_a_tv_that_has_not_left_the_start_is_starving(now):
    silent = headless_position.StreamClock()
    silent.start(600.0, 7200.0, confirmed=False)
    waiting = [silent, started(seconds=0.0, state="BUFFERING"), started(state="PAUSED")]
    stuck = started(seconds=0.0)  # says PLAYING, but each fresh report is still at zero
    now[0] += 1200.0
    stuck.observe({"player_state": "PLAYING", "current_time": 0.0, "status_stamp": 2.0}, True)
    assert all(clock.starving(1300.0) for clock in [*waiting, stuck])


def test_a_tv_told_to_play_before_its_first_report_is_starving_until_time_passes_or_it_buffers(now):
    clock = headless_position.StreamClock()
    clock.start(600.0, 7200.0, confirmed=False)
    clock.transport("PAUSED")
    clock.transport("PLAYING")  # the command was accepted; no picture is proven yet
    assert clock.starving(20.0)
    now[0] += 13.0
    assert not clock.starving(20.0)  # presumed playing: seven seconds in hand
    now[0] += 2.0
    assert clock.starving(20.0)  # and never presumed fed for longer than its lead lasts
    clock.observe({"player_state": "BUFFERING", "current_time": 0.0, "status_stamp": 1.0}, True)
    assert clock.starving(1300.0)


def test_a_pause_at_the_start_and_a_seek_are_judged_from_where_the_tv_now_is(now):
    clock = started(state="PAUSED")
    now[0] += 1200.0
    clock.transport("PLAYING")
    now[0] += 10.0
    assert not clock.starving(100.0)
    clock.transport("PLAYING", 690.0)  # 90 stream seconds: ten left
    assert not clock.starving(100.0)
    now[0] += 5.0
    assert clock.starving(100.0)
