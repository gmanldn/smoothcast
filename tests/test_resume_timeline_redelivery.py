"""A cached Cast status delivered again cannot move the playhead (#9349, #9085).

Real wiring: pychromecast ``MediaStatus`` -> backend listeners -> ``ReceiverWatch`` -> clock."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import headless_position as hp
import pychromecast_backend as pb
import receiver_watch

media_module = pytest.importorskip("pychromecast.controllers.media")


class Receiver:
    def __init__(self, monkeypatch):
        self.now = [50.0]
        monkeypatch.setattr(hp.time, "monotonic", lambda: self.now[0])
        self.media = media_module.MediaStatus()
        self.cast = SimpleNamespace(
            media_controller=SimpleNamespace(status=self.media),
            status=SimpleNamespace(app_id="CC1AD845", session_id="s", volume_level=1.0))
        backend = pb.PyChromecastBackend()
        backend._casts["tv"] = self.cast
        self.clock = hp.StreamClock()
        watch = receiver_watch.ReceiverWatch(lambda event: None)
        watch.on_sample = self.clock.observe
        watch.arm("film")
        backend._subscribers["tv"] = {watch.feed}
        self.listener = pb._MediaStatusListener(backend, "tv", self.cast)
        self.volume = pb._CastStatusListener(backend, "tv", self.cast)
        self.clock.start(0.0, 7200.0)
        self.status("PLAYING", 100.0)

    def status(self, state, seconds):
        self.media.update({"status": [{"playerState": state, "currentTime": seconds, "mediaSessionId": 1,
                                       "media": {"contentId": "http://x/s.m3u8"}}]})
        self.listener.new_media_status(self.media)

    def change_volume(self):
        self.cast.status.volume_level = 0.5
        self.volume.new_cast_status(self.cast.status)

    def seek_acknowledged(self, target):
        self.clock.transport(self.clock.display()[2], target)


@pytest.mark.parametrize("replies", [
    (("PLAYING", 1000.0),),  # one PLAYING reply
    (("BUFFERING", 1000.0), ("PLAYING", 1000.3)),  # playing before the command thread resumes
    (),  # no status with the reply: the cache is still from before the seek
])
def test_volume_change_after_a_seek_does_not_rewind(monkeypatch, replies):
    tv = Receiver(monkeypatch)
    for state, seconds in replies:
        tv.status(state, seconds)
    tv.seek_acknowledged(1000.0)
    tv.now[0] += 300
    before = tv.clock.display()
    confirmed = tv.clock.value()
    tv.change_volume()
    assert tv.clock.display() == before
    assert tv.clock.value() == confirmed


@pytest.mark.parametrize("remote", [1000.0, 101.0, 100.0, 0.0])
def test_a_tv_remote_rewind_after_a_seek_is_followed(monkeypatch, remote):
    tv = Receiver(monkeypatch)
    tv.seek_acknowledged(1000.0)
    tv.status("PLAYING", 1001.0)
    tv.status("BUFFERING", remote)
    tv.status("PLAYING", remote)
    assert tv.clock.value() == remote


def test_the_same_position_reported_anew_is_a_new_report(monkeypatch):
    tv = Receiver(monkeypatch)
    tv.status("PLAYING", 1000.0)
    tv.seek_acknowledged(1000.0)
    tv.now[0] += 300
    monkeypatch.setattr(media_module, "datetime", _Later)
    tv.status("PLAYING", 1000.0)  # the TV remote went back to the seek target
    assert tv.clock.display()[0] == 1000.0


@pytest.mark.parametrize("cached,command", [("PLAYING", "PAUSED"), ("PAUSED", "PLAYING")])
def test_a_redelivery_cannot_undo_an_acknowledged_pause_or_resume(monkeypatch, cached, command):
    tv = Receiver(monkeypatch)
    tv.status(cached, 1000.0)
    tv.clock.transport(command)
    before = tv.clock.display()
    tv.now[0] += 300
    tv.change_volume()
    assert tv.clock.display()[2] == command
    tv.now[0] += 300
    assert tv.clock.display()[2] == command
    if command == "PAUSED":
        assert tv.clock.display() == before


def test_a_tv_remote_resume_after_an_acknowledged_pause_is_followed(monkeypatch):
    tv = Receiver(monkeypatch)
    tv.status("PLAYING", 1000.0)
    tv.clock.transport("PAUSED")
    tv.change_volume()
    monkeypatch.setattr(media_module, "datetime", _Later)
    tv.status("PLAYING", 1000.0)
    assert tv.clock.display()[2] == "PLAYING"


@pytest.mark.parametrize("command", [None, "PAUSED"])
def test_a_redelivery_after_a_dropout_restores_the_confirmed_state(monkeypatch, command):
    tv = Receiver(monkeypatch)
    tv.status("PLAYING", 1000.0)
    if command:
        tv.clock.transport(command)
    tv.clock.observe(None, False)  # a missed status read
    tv.seek_acknowledged(2000.0)  # the seek passes BUFFERING: not a commanded state
    tv.change_volume()
    assert tv.clock.display()[2] == (command or "PLAYING")


class _Later:
    @staticmethod
    def now(tz=None):
        from datetime import datetime, timedelta
        return datetime.now(tz) + timedelta(seconds=300)

    @staticmethod
    def utcnow():  # PyChromecast 13.1.0 stamps last_updated with this
        from datetime import timezone
        return _Later.now(timezone.utc).replace(tzinfo=None)
