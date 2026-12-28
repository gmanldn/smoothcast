"""An advert's length must never stand in for the YouTube video's (#9365)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import cast_receiver_port
import headless_portal
import native_youtube as yt
from headless_position import StreamClock
from test_ring1_native_youtube import ITEM, status

AD, FILM = 15.0, 600.0


def sample(position=None, duration=None, state="PLAYING", **extra):
    return status(state, current_time=position, duration=duration, **extra)


def clock(duration=AD):
    """As the native LOAD seeds it: from the first confirming status."""
    value = StreamClock()
    value.start(0.0, duration)
    value.native_player()
    return value


def feed(value, *samples):
    for info in samples:
        value.observe(info, True)
    return value.value(), value.duration()


def test_pre_roll_length_is_replaced_by_the_video():
    value = clock()
    feed(value, sample(3, AD), sample(14, AD))
    assert feed(value, sample(0, FILM, "BUFFERING")) == (0, FILM)
    assert feed(value, sample(40, FILM)) == (40, FILM)


@pytest.mark.parametrize("known", [None, FILM])
def test_mid_roll_keeps_the_video_length_and_place(known):
    value = clock(FILM)
    if known:
        value.note_length(known)
    feed(value, sample(300, FILM))
    assert feed(value, sample(0, AD, "BUFFERING"), sample(4, AD), sample(14, AD)) == (300, FILM)
    assert value.display()[2] == "BUFFERING"  # no projection while the advert runs
    assert feed(value, sample(301, FILM)) == (301, FILM)


@pytest.mark.parametrize("missing", [None, 0, float("nan"), True, "15"])
def test_missing_length_never_erases_a_known_one(missing):
    value = clock(FILM)
    assert feed(value, sample(20, missing), sample(21, missing, "BUFFERING"))[1] == FILM


@pytest.mark.parametrize("advert, video", [(180.0, 45.0), (30.0, 19.0)])
def test_longer_advert_without_a_catalogue_length_is_not_shown_for_the_video(advert, video):
    value = clock(advert)
    feed(value, sample(8, advert))
    assert feed(value, sample(1, video)) == (1, None)
    assert feed(value, sample(12, video)) == (12, None)
    assert value.display()[2] == "PLAYING"  # the video is followed, not held as an advert
    value.note_length(video)
    assert value.duration() == video


@pytest.mark.parametrize("latched", [AD, 1800.0, 0.0])
def test_catalogue_length_outranks_the_advert_and_cannot_be_overwritten(latched):
    value = clock(latched)
    feed(value, sample(9, latched or None))
    value.note_length(FILM)
    value.note_length(FILM)
    assert value.duration() == FILM
    assert value.value() == (9 if not latched else 0)  # an advert's place is dropped
    assert feed(value, sample(12, AD))[1] == FILM
    assert feed(value, sample(50, 599.6)) == (50, FILM)


def test_long_advert_before_a_short_video_follows_the_catalogue():
    value = clock(180)
    value.note_length(30)
    assert feed(value, sample(100, 180)) == (0, 30)
    assert feed(value, sample(2, 30)) == (2, 30)


def test_length_left_over_from_an_advert_is_dropped_once_playback_passes_it():
    value = clock()
    assert feed(value, sample(14, AD), sample(90, AD)) == (90, None)
    value = clock()
    value.note_length(FILM)
    assert feed(value, sample(90, AD)) == (90, FILM)


def test_resume_target_is_not_clamped_to_an_advert():
    value = clock()
    value.transport("PLAYING", 200.0)
    assert value.value() == 200
    value.note_length(FILM)
    assert value.value() == 200


def test_redelivered_status_still_cannot_rewind_a_seek():
    value = clock(FILM)
    old = sample(10, FILM, status_stamp=1.0)
    feed(value, old)
    value.transport("PLAYING", 100.0)
    assert feed(value, old) == (100, FILM)


def test_cast_port_load_during_pre_roll_reaches_the_video_length(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    port._cast = object()
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "retire", lambda: None)
    monkeypatch.setattr(port, "_own_backend", lambda _name: lambda *a, **k: sample(1, AD))
    monkeypatch.setattr(yt, "launch", lambda *a: sample(1, AD))
    port._load_entry(ITEM, 0.0)
    assert port.wait_loaded(2)
    assert port.duration_for(ITEM) == AD  # nothing better is known yet
    port.note_length("sc-youtube:" + "x" * 11, FILM)
    assert port.duration_for(ITEM) == AD
    port.note_length(ITEM, FILM)
    port.observe(sample(5, AD), True)
    assert (port.duration_for(ITEM), port.position()) == (FILM, 0)
    port.observe(sample(7, FILM), True)
    assert (port.duration_for(ITEM), port.position()) == (FILM, 7)


def test_portal_status_hands_the_catalogue_length_to_the_owner():
    calls = []

    def read(item):
        calls.append(("read", item))
        raise StopIteration

    host = SimpleNamespace(
        owner=SimpleNamespace(
            room=SimpleNamespace(snapshot=lambda: {"playback": {
                "owner": "core", "status": "playing", "item": ITEM, "position": 0.0}}),
            note_length=lambda item, seconds: calls.append(("note", item, seconds)),
            playback_duration=read),
        queue=[], _youtube_metadata=SimpleNamespace(
            sync=lambda _items: None, view=lambda _item: {"duration": FILM}))
    with pytest.raises(StopIteration):  # the length is read only after the note
        headless_portal.HeadlessPortalHost.status(host)
    assert calls == [("note", ITEM, FILM), ("read", ITEM)]
