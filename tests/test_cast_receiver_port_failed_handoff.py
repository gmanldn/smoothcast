"""A failed LOAD must not leave the replaced item playing with no session (#3251).

The port retires the previous stream without a STOP before the new LOAD. When that
LOAD fails, the TV may still play the old item from its buffer: STOP it, only while
the TV reports that exact URL and nothing newer has taken over (#8818).
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port
import cast_receiver_subtitles as subtitles
import streamer

OLD = "http://host:1/old.m3u8"
NEW = "http://host:1/new.m3u8"


class Session:
    """Fake encoder and LOAD; the exact-URL STOP is the real engine's."""

    stop_owned_hls = streamer.Session.stop_owned_hls

    def __init__(self, url, during):
        self.url, self.during, self.state = url, during, None
        self.on_receiver_load = None

    def start_transcode(self, info, start, *, device, **kwargs):
        if self.during is not None:
            self.during()
        if self.on_receiver_load is not None and not self.on_receiver_load(self.url):
            raise streamer.StreamError("Cast generation superseded before receiver load")
        self.state = SimpleNamespace(mode="transcode", device=device, stream_url=self.url)

    def stop(self, device, *, send_stop=True):
        assert send_stop is False  # the port never STOPs blind here
        self.state = None


@pytest.fixture
def rig(monkeypatch):
    tv = {"content_id": OLD, "player_state": "PLAYING"}
    stops, during = [], []
    urls = iter([OLD, NEW, NEW])
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1",
        session_factory=lambda: Session(next(urls), during.pop(0) if during else None))

    def connect():
        port._device = "dev"
        return "dev"

    def command(device, *args, **kwargs):
        stops.append((device, *args))
        return True, ""

    monkeypatch.setattr(port, "_connect", connect)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **kw: object())
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    monkeypatch.setattr(streamer.castctl, "info", lambda device, **kw: dict(tv))
    monkeypatch.setattr(streamer.castctl, "command", command)

    def load(media):
        port.begin_load()  # as the owner does: cancellation is armed
        return port.load(media)

    assert load("old.mp4")
    return SimpleNamespace(port=port, load=load, tv=tv, stops=stops, during=during)


def fail():
    raise RuntimeError("receiver refused the LOAD")


def test_a_failed_load_stops_the_replaced_item_once(rig):
    rig.during.append(fail)
    assert rig.load("new.mp4") is False
    assert rig.stops == [("dev", "stop")] and rig.port._session is None
    assert rig.load("third.mp4")  # a later success owes nothing
    assert rig.stops == [("dev", "stop")] and rig.port._retired is None


@pytest.mark.parametrize("seen", [
    {"content_id": "http://elsewhere/film.mp4", "player_state": "PLAYING"},
    {"content_id": OLD, "player_state": "IDLE"},
])
def test_a_failed_load_never_stops_anything_else(rig, seen):
    rig.tv.update(seen)
    rig.during.append(fail)
    assert rig.load("new.mp4") is False
    assert rig.stops == []


def test_a_successful_replacement_sends_no_stop(rig):
    assert rig.load("new.mp4")
    assert rig.stops == [] and rig.port._retired is None


def test_a_cancelled_load_sends_no_stop(rig):
    def cancel():
        rig.port.cancel_load()
        fail()

    rig.during.append(cancel)
    assert rig.load("new.mp4") is False
    assert rig.stops == []


def test_a_cancel_right_after_retiring_sends_no_stop(rig, monkeypatch):
    retire = rig.port._stop_session

    def retire_then_cancel(session, **kwargs):
        rig.port.cancel_load()
        return retire(session, **kwargs)

    monkeypatch.setattr(rig.port, "_stop_session", retire_then_cancel)
    assert rig.load("new.mp4") is False
    assert rig.stops == []


def test_a_load_the_owner_superseded_sends_no_stop(rig):
    rig.port.bind_hls_identity(lambda url: False)
    assert rig.load("new.mp4") is False
    assert rig.stops == []


@pytest.mark.parametrize("third_fails_in_probe", [False, True])
def test_a_jumped_load_leaves_the_stop_to_the_one_that_took_over(rig, monkeypatch, third_fails_in_probe):
    def jumped():  # #8818: another caster's cast cancels this stuck one
        rig.port.cancel_load()
        fail()

    rig.during.append(jumped)
    assert rig.load("stuck.mp4") is False and rig.stops == []
    if third_fails_in_probe:
        monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **kw: fail())
    else:
        rig.during.append(fail)
    assert rig.load("jumper.mp4") is False
    assert rig.stops == [("dev", "stop")]


def test_a_session_that_cannot_be_built_still_stops_the_replaced_item(rig, monkeypatch):
    monkeypatch.setattr(rig.port, "_session_factory", fail)
    assert rig.load("new.mp4") is False
    assert rig.stops == [("dev", "stop")]


@pytest.mark.parametrize("captioned", [True, False])
def test_a_load_that_fails_on_its_captions_is_tried_once_without_them(rig, monkeypatch, captioned):
    """#8530: a failed caption restart must not end the film."""
    starts = []

    def subtitle_args(media, info, cfg):
        off = rig.port._subtitle_choice[1] == subtitles.OFF
        rig.port._subtitle_loaded = {"media": media, "delay": 0, "selected":
                                     subtitles.OFF if off or not captioned else 0}
        return {}

    def start(session, info, start_at, **kwargs):
        starts.append(start_at)
        fail()

    monkeypatch.setattr(rig.port, "_subtitle_args", subtitle_args)
    monkeypatch.setattr(Session, "start_transcode", start)
    rig.port.begin_load()
    assert rig.port.load("new.mp4", start=40.0) is False
    assert starts == ([40.0, 40.0] if captioned else [40.0])


def test_the_retry_without_captions_casts_the_film(rig, monkeypatch):
    attempts = []
    started = Session.start_transcode

    def subtitle_args(media, info, cfg):
        off = rig.port._subtitle_choice[1] == subtitles.OFF
        rig.port._subtitle_loaded = {"media": media, "delay": 0,
                                     "selected": subtitles.OFF if off else 0}
        return {}

    def start(session, info, start_at, **kwargs):
        attempts.append(start_at)
        if len(attempts) == 1:
            fail()
        started(session, info, start_at, **kwargs)

    monkeypatch.setattr(rig.port, "_subtitle_args", subtitle_args)
    monkeypatch.setattr(Session, "start_transcode", start)
    assert rig.load("new.mp4")
    assert len(attempts) == 2 and rig.stops == [] and rig.port._session is not None


def test_a_superseded_load_is_never_replayed_without_captions(rig, monkeypatch):
    starts = []
    started = Session.start_transcode

    def subtitle_args(media, info, cfg):
        rig.port._subtitle_loaded = {"media": media, "delay": 0, "selected": 0}
        return {}

    def start(session, info, start_at, **kwargs):
        starts.append(start_at)
        started(session, info, start_at, **kwargs)

    monkeypatch.setattr(rig.port, "_subtitle_args", subtitle_args)
    monkeypatch.setattr(Session, "start_transcode", start)
    rig.port.bind_hls_identity(lambda url: False)
    assert rig.load("new.mp4") is False
    assert len(starts) == 1


def test_the_live_read_requires_our_exact_stream(rig):
    """#8530: the guard before an unasked caption restart, on the real port."""
    assert rig.port.live_state("old.mp4") == "PLAYING"
    rig.tv["player_state"] = "PAUSED"
    assert rig.port.live_state("old.mp4") == "PAUSED"
    for seen in ({"content_id": "http://elsewhere/film.mp4", "player_state": "PLAYING"},
                 {"content_id": OLD, "player_state": "IDLE"}):
        rig.tv.update(seen)
        assert rig.port.live_state("old.mp4") == ""
