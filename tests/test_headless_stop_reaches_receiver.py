"""Stop during an in-flight LOAD reaches the receiver (Refs #9641): real port, fake TV."""
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port
import streamer
import withdrawn_stop

OLD = "http://host:1/old.m3u8"
NEW = "http://host:1/new.m3u8"
OTHER = "http://elsewhere/film.mp4"


class Session:
    """Fake encoder and LOAD; the exact-URL STOP is the real engine's."""

    stop_owned_hls = streamer.Session.stop_owned_hls

    def __init__(self, url, during):
        self.url, self.during, self.state = url, during, None
        self.on_receiver_load = None

    def start_transcode(self, info, start, *, device, **kwargs):
        assert self.on_receiver_load is None or self.on_receiver_load(self.url)
        if self.during is not None:
            self.during()
        self.state = SimpleNamespace(mode="transcode", device=device, stream_url=self.url)

    def stop(self, device, *, send_stop=True):
        self.state = None
        return True


class TV:
    def __init__(self):
        self.content, self.stops, self.lands, self.reads = None, [], None, 0

    def info(self, device, **kwargs):
        self.reads += 1
        if self.lands is not None and self.reads >= self.lands[0]:
            self.content, self.lands = self.lands[1], None
        return {"content_id": self.content, "player_state": "PLAYING" if self.content else "IDLE"}

    def command(self, device, *args, **kwargs):
        self.stops.append(self.content)
        self.content = None
        return True, ""


@pytest.fixture
def rig(monkeypatch):
    tv, during = TV(), []
    urls = iter([OLD, NEW])
    first = []
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1",
        session_factory=lambda: Session(next(urls), during.pop(0) if during else None))

    def connect():
        port._device = "dev"
        return "dev"

    monkeypatch.setattr(port, "_connect", connect)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **kw: object())
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    monkeypatch.setattr(streamer.castctl, "info", tv.info)
    monkeypatch.setattr(streamer.castctl, "command", tv.command)
    monkeypatch.setattr(withdrawn_stop, "SETTLE", 0.3)
    monkeypatch.setattr(withdrawn_stop, "POLL", 0.01)

    def load(media):
        port.begin_load()  # as the owner does: cancellation is armed
        return port.load(media)

    def withdraw_reload(lands_after=None):
        """Stop pressed after the LOAD was sent; the TV takes it ``lands_after`` reads later."""
        def cancel():
            port.cancel_load()
            if lands_after is not None:
                tv.lands = (tv.reads + lands_after, NEW)
            raise RuntimeError("cancelled while waiting for the receiver")

        during.append(cancel)
        assert load("new.mp4") is False

    def playing():
        assert load("old.mp4")
        tv.content = OLD
        first.append(True)

    return SimpleNamespace(port=port, tv=tv, playing=playing, withdraw=withdraw_reload)


@pytest.mark.parametrize("lands_after", [1, 4])
def test_stop_ends_the_old_stream_and_the_load_that_lands_around_it(rig, lands_after):
    rig.playing()
    rig.withdraw(lands_after)
    assert rig.port.stop() is True
    assert rig.tv.content is None and rig.tv.stops[-1] == NEW and set(rig.tv.stops) <= {OLD, NEW}


def test_stop_ends_the_old_stream_when_the_new_load_never_lands(rig):
    rig.playing()
    rig.withdraw()
    assert rig.port.stop() is True
    assert rig.tv.stops == [OLD]


def test_stop_during_the_first_load_catches_it_when_it_lands(rig):
    rig.port._session_factory = lambda: Session(NEW, lambda: (rig.port.cancel_load(), 1 / 0))
    rig.port.begin_load()
    assert rig.port.load("new.mp4") is False
    rig.tv.lands = (rig.tv.reads + 3, NEW)
    assert rig.port.stop() is True
    assert rig.tv.stops == [NEW]


def test_stop_never_touches_another_senders_cast(rig):
    rig.playing()
    rig.withdraw()
    rig.tv.content = OTHER
    assert rig.port.stop() is False
    assert rig.tv.stops == [] and rig.tv.content == OTHER
