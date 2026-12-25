"""The queue survives the new media session a TV can open after an advert (#9465)."""
from __future__ import annotations

import pytest

import cast_receiver_port
import native_youtube as yt
import receiver_watch as rw
from cast_receiver_youtube import CastReceiverYouTubeMixin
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
