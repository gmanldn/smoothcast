"""The daemon's exit through lifecycle_core.shutdown (#3284, #2007)."""
from __future__ import annotations

import headless_lifecycle
import headless_owner


class Rx:
    name = "fake"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def load(self, media):
        self.calls.append("load")
        return True

    def stop(self):
        self.calls.append("stop")
        return True

    pause = resume = lambda self: True
    seek = set_volume = lambda self, _value: True


def _playing():
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx)
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"] is True
    return owner, rx


def _run(owner, **kwargs):
    events: list[str] = []
    host = headless_lifecycle.shutdown(
        owner, save_state=lambda: events.append("save"),
        stop_core=lambda: events.append("core"), **kwargs)
    return host, events


def test_signal_stops_the_live_cast_releases_the_receiver_and_saves_state():
    owner, rx = _playing()
    host, events = _run(owner, reason="signal")
    assert rx.calls == ["load", "stop"]
    playback = owner.room.snapshot()["playback"]
    assert playback["owner"] is None and playback["status"] == "idle"
    assert events.count("save") == 1 and "core" in events
    assert host.session is None and not host._shutdown_refused


def test_a_close_without_consent_never_stops_a_live_cast():
    owner, rx = _playing()
    host, events = _run(owner, reason="close")  # default confirm port never agrees
    assert rx.calls == ["load"]
    assert host._shutdown_refused == "live_cast"
    assert owner.room.snapshot()["playback"]["owner"] == headless_owner.OWNER_ID
    assert events == []  # nothing was torn down


def test_a_close_with_consent_stops_the_cast():
    owner, rx = _playing()
    _run(owner, reason="close", confirm=lambda _prompt: True)
    assert rx.calls == ["load", "stop"]


def test_idle_signal_exit_saves_state_and_sends_nothing_to_the_receiver():
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx)
    host, events = _run(owner, reason="signal")
    assert rx.calls == [] and events.count("save") == 1


def test_no_receiver_attached_still_runs_the_plan():
    host, events = _run(headless_owner.HeadlessOwner(), reason="signal")
    assert host.session is None and events.count("save") == 1 and "core" in events
