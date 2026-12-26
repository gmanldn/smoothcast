"""The queue survives the new media session a TV can open after an advert (#9465)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pychromecast.controllers.media import MediaStatus

import cast_receiver_port
import native_youtube as yt
import receiver_watch as rw
import test_ring1_native_youtube as yt_video
from cast_receiver_youtube import CastReceiverYouTubeMixin
from pychromecast_backend import PyChromecastBackend
from test_ring1_native_youtube import ITEM, OTHER, status

FILM = 600.0


def at(position, duration=FILM, state="PLAYING", **extra):
    return status(state, current_time=position, duration=duration, **extra)


def _after_advert():
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.arm(ITEM)
    watch.note_length(ITEM, FILM)
    for sample in (at(300), at(0, 15), at(14, 15)):
        watch.feed(sample)
    return watch, events


@pytest.mark.parametrize("state", ["PLAYING", "BUFFERING", "PAUSED"])
def test_a_new_media_session_after_an_advert_keeps_the_queue_watching(state):
    watch, events = _after_advert()
    assert watch.feed(at(301, state=state, media=2)) is None
    assert watch.feed(at(14, 15)) is None  # late redelivery of the old session
    assert not events
    assert watch.feed(at(600, state="IDLE", media=2, idle_reason="FINISHED")).kind == rw.FINISHED


@pytest.mark.parametrize("changed", [at(301, media=2, receiver="receiver-2"), status(media=2, video=OTHER)],
                         ids=["another app session", "another video"])
def test_an_advert_never_excuses_another_session_or_video(changed):
    watch, _events = _after_advert()
    assert watch.feed(changed).kind == rw.LOST


def test_transport_follows_only_our_videos_new_media_session():
    port = CastReceiverYouTubeMixin()
    port._youtube_session = yt.session(status())
    for foreign in (status(video=OTHER, media=2), status(receiver="receiver-2", media=2),
                    status("IDLE", media=2), None):
        port._follow_youtube(foreign)
        assert port._youtube_session == yt.session(status())
    port._follow_youtube(status(media=2))
    assert port._youtube_session == yt.session(status(media=2))


def test_stop_and_pause_reach_the_renewed_session(monkeypatch):
    """The port's status sample must carry transport over to the renewed session."""
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    current, sent = [status()], []
    port._device = "tv"
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: current[0])
    monkeypatch.setattr(yt, "launch", lambda cast, video, read, cancel: read())
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda device, *args, **kw: (sent.append(args[0]) or True, ""))
    assert port.load(ITEM)
    current[0] = status(media=2)
    assert not port.pause() and not sent  # not ours until a sample confirms it
    port.observe(current[0], True)
    assert port.pause() and port.stop()
    assert sent == ["pause", "stop"]


def _short_clip(elapsed, *, known=None, then=()):
    """A 20 s clip playing for ``elapsed`` seconds, with no IDLE status after it."""
    now = [0.0]
    watch = rw.ReceiverWatch(lambda _event: None)
    watch.arm(ITEM)
    watch._head.clock = lambda: now[0]
    if known:
        watch.note_length(ITEM, known)
    watch.feed(at(0, 20))
    for sample in then:
        watch.feed(sample)
    now[0] = elapsed
    return watch


def _next_video(**extra):
    return status(**{"video": OTHER, "media": 2, "current_time": 0, "duration": 200, **extra})


@pytest.mark.parametrize("state", ["PLAYING", "BUFFERING"])
def test_a_short_clip_that_goes_straight_to_another_video_advances(state):
    event = _short_clip(20).feed(_next_video(state=state))
    assert (event.kind, event.ran_out) == (rw.FINISHED, True)


@pytest.mark.parametrize("elapsed, known, then, after", [
    (8, None, (), {}),
    (60, None, (), {}),
    (18, None, (), {}),
    (20, None, (), {"receiver": "receiver-2"}),
    (20, None, (), {"app_id": "CC1AD845"}),
    (20, None, (at(8, 20, "PAUSED"),), {}),
    (20, 600.0, (), {}),
], ids=["mid-clip pick", "long after the end", "two seconds to spare", "another session", "another app",
        "paused short of the end", "an advert in a longer video"])
def test_another_video_is_left_alone_unless_our_short_clip_ran_out(elapsed, known, then, after):
    event = _short_clip(elapsed, known=known, then=then).feed(_next_video(**after))
    assert event is None or event.kind == rw.LOST


def test_a_mid_roll_advert_running_out_is_not_our_video():
    watch = _short_clip(0, then=(at(300, FILM), at(0, 20)))
    assert watch.feed(_next_video()).kind == rw.LOST


def _pushed(position, rate, video=yt_video.VIDEO, media=1, duration=FILM):
    """A status as the push feed builds it from the TV's own MEDIA_STATUS message."""
    reported = MediaStatus()
    reported.update({"status": [{
        "mediaSessionId": media, "playerState": "PLAYING", "currentTime": position,
        "playbackRate": rate, "media": {"contentId": video, "duration": duration}}]})
    app = SimpleNamespace(app_id=yt.APP, is_stand_by=False, is_active_input=True)
    info = PyChromecastBackend._status_dict(None, reported, app)
    return {**info, "receiver_session_id": "receiver-1"}


def _then_another_video(rate, position=400.0, elapsed=99.0):
    now = [0.0]
    watch = rw.ReceiverWatch(lambda _event: None)
    watch.arm(ITEM)
    watch.note_length(ITEM, FILM)
    watch._head.clock = lambda: now[0]
    watch.feed(_pushed(position, rate))
    now[0] = elapsed
    return watch.feed(_pushed(0, 1, video=OTHER, media=2, duration=200))


def test_the_queue_moves_on_after_a_video_watched_at_double_speed():
    event = _then_another_video(2)
    assert (event.kind, event.ran_out) == (rw.FINISHED, True)


@pytest.mark.parametrize("rate, position, elapsed", [
    (1, 400, 99), (2, 400, 90), (0, 400, 99), (100, 400, 6), ("2", 400, 99), (True, 400, 99),
    (None, 400, 99), (float("nan"), 400, 99), (-2, 400, 99),
], ids=["normal speed", "double speed, 20s short", "zero", "huge", "text", "boolean", "absent",
        "not a number", "negative"])
def test_a_pick_is_still_a_pick_whatever_rate_the_tv_reports(rate, position, elapsed):
    assert _then_another_video(rate, position, elapsed).kind == rw.LOST
