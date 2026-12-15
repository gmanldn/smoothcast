"""The headless cast helper must ride out a reconnect, not fail the LOAD (#7584, #7480)."""
import pytest

import headless_cast_helper as helper


class Down(Exception):
    pass


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _flaky(failures):
    state = {"calls": 0}

    def call():
        state["calls"] += 1
        if state["calls"] <= failures:
            raise Down("Chromecast is connecting...")
        return "ok"
    return call, state


def test_retries_until_the_receiver_finishes_connecting():
    clock, (call, state) = Clock(), _flaky(2)
    assert helper.retry_while_connecting(call, not_connected=Down, clock=clock,
                                         sleep=clock.sleep) == "ok"
    assert state["calls"] == 3


def test_gives_up_at_the_deadline_with_the_original_error():
    clock, (call, _state) = Clock(), _flaky(10 ** 6)
    with pytest.raises(Down):
        helper.retry_while_connecting(call, not_connected=Down, deadline_s=1.0,
                                      clock=clock, sleep=clock.sleep)
    assert len(clock.sleeps) * helper.CONNECT_POLL_S <= 1.0 + helper.CONNECT_POLL_S


def test_other_errors_are_not_retried():
    clock = Clock()

    def boom():
        raise ValueError("bad media")
    with pytest.raises(ValueError):
        helper.retry_while_connecting(boom, not_connected=Down, clock=clock, sleep=clock.sleep)
    assert clock.sleeps == []


def test_deadline_stays_under_the_streamer_confirmation():
    assert helper.CONNECT_DEADLINE_S < 30.0
