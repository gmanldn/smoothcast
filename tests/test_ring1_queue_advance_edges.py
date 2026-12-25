"""Auto-advance edges (#9710): YouTube to a file, short clips, Next racing the advance."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

import cast_receiver_port
import headless_owner
import headless_portal
import native_youtube as yt
import receiver_status_feed
from test_headless_owner import FakeReceiver
from test_ring1_native_youtube import ITEM, OTHER, status
from test_ring1_youtube_queue_authority import NEAR_END, SECOND, Room, at, pick


def clip(position, state="PLAYING", **extra):
    return at(position, 30.0, state, **extra)


CLIP_DONE = clip(30, "IDLE", idle_reason="FINISHED")


def test_a_finished_video_followed_by_a_file_closes_the_youtube_app():
    room = Room([ITEM, "local.mkv"], True)
    room.feed(*NEAR_END, status("IDLE", idle_reason="FINISHED"))
    assert room.loads == [ITEM, "local.mkv"] and room.ended == [True]


@pytest.mark.parametrize("after", [pick(), status(video=OTHER, media=None, state="IDLE")],
                         ids=["the app's up-next", "idle naming no media"])
def test_a_short_clip_of_unknown_length_hands_on_to_the_queue(after):
    room = Room([ITEM, "local.mkv"], True, length=None)
    clock = [0.0]
    room.statuses[0].watch._head.clock = lambda: clock[0]
    room.feed(clip(1), clip(29), CLIP_DONE)
    assert room.loads == [ITEM]  # it may have been an advert: wait to see
    clock[0] += 60.0
    room.feed(after)
    assert room.loads == [ITEM, "local.mkv"] and room.ended == [True]


def test_a_short_clip_of_unknown_length_advances_on_a_later_idle_read():
    room = Room([ITEM, SECOND], True, length=None)
    clock = [0.0]
    watch = room.statuses[0].watch
    watch._head.clock = lambda: clock[0]
    room.feed(clip(1), clip(29), CLIP_DONE)
    assert watch.short_end_held
    clock[0] += 60.0
    room.feed(CLIP_DONE)
    assert room.loads == [ITEM, SECOND] and not watch.short_end_held


def test_a_video_resuming_after_a_short_advert_is_not_advanced():
    room = Room([ITEM, SECOND], True, length=None)
    clock = [0.0]
    room.statuses[0].watch._head.clock = lambda: clock[0]
    room.feed(clip(1), CLIP_DONE, status("BUFFERING"), at(1), at(100))
    clock[0] += 60.0
    room.feed(at(160))
    assert room.loads == [ITEM] and room.playing == ITEM


def test_a_stop_after_a_held_short_clip_is_not_an_advance():
    room = Room([ITEM, SECOND], True, length=None)
    room.feed(clip(1), CLIP_DONE, clip(30, "IDLE", idle_reason="CANCELLED"))
    assert room.loads == [ITEM] and room.playing is None


def pinned_clip_room(items):
    room = Room(items, True, length=None)
    clock = [0.0]
    room.statuses[0].watch._head.clock = lambda: clock[0]
    return room, clock


@pytest.mark.parametrize("reason", [None, "INTERRUPTED"], ids=["no reason", "interrupted"])
@pytest.mark.parametrize("length_on_end", [True, False], ids=["same status", "app reset"])
def test_a_short_clip_that_ran_out_without_finished_hands_on(reason, length_on_end):
    room, clock = pinned_clip_room([ITEM, SECOND])
    end = clip(30, "IDLE", **({"idle_reason": reason} if reason else {}))
    if not length_on_end:
        end.update(current_time=0.0, duration=None)
    room.feed(clip(1), clip(29), end)
    assert room.loads == [ITEM]  # still possibly an advert
    clock[0] += 60.0
    room.feed(end)
    assert room.loads == [ITEM, SECOND] and room.playing == SECOND


def test_a_short_clip_that_ran_out_unreported_hands_on():
    room, clock = pinned_clip_room([ITEM, SECOND])
    room.feed(clip(1))
    clock[0] += 29.0  # nothing pushed while it played out
    end = clip(0, "IDLE")
    room.feed(end)
    clock[0] += 60.0
    room.feed(end)
    assert room.loads == [ITEM, SECOND]


@pytest.mark.parametrize("last, reason", [
    (clip(10), "INTERRUPTED"), (clip(10), None), (clip(25, "PAUSED"), "INTERRUPTED"),
    (clip(29), "CANCELLED"),
], ids=["another sender mid-clip", "idle mid-clip", "paused short of the end", "user stop"])
def test_a_short_clip_that_did_not_run_out_is_never_advanced(last, reason):
    room, clock = pinned_clip_room([ITEM, SECOND])
    end = clip(0, "IDLE", **({"idle_reason": reason} if reason else {}))
    room.feed(clip(1), last, end)
    clock[0] += 60.0
    room.feed(end, pick())
    assert room.loads == [ITEM]


@pytest.mark.parametrize("finished_first", [True, False], ids=["auto-advance", "next refused"])
def test_a_refused_youtube_load_closes_the_app_before_the_queue_loads_a_file(finished_first):
    room = Room([ITEM, SECOND, "local.mkv"], True)
    load = room.receiver.load
    order = []

    def refusing(media, *args, **kwargs):
        order.append(media)
        ok = load(media, *args, **kwargs)
        return False if media == SECOND else ok

    room.receiver.load = refusing
    room.receiver.end_youtube = lambda *_: order.append("close")
    if finished_first:
        room.feed(*NEAR_END, status("IDLE", idle_reason="FINISHED"))
    else:
        room.owner.step(1)
        order.clear()
        room.owner._advance_locked(room.receiver, SECOND, 0)  # the queue's own choice
    assert order == [SECOND, "close", "local.mkv"]


def test_a_refused_youtube_load_leaves_an_app_the_port_can_still_close(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    port._device = "tv"
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: status())
    monkeypatch.setattr(yt, "launch", lambda cast, video, read, cancel: read())
    assert port.load(ITEM)
    monkeypatch.setattr(yt, "launch", lambda cast, video, read, cancel: None)
    quits = []
    port._cast = SimpleNamespace(quit_app=lambda: quits.append(True))
    assert not port.load(SECOND)
    assert not port.taken_over()
    assert port.end_youtube(False) and quits == [True]


def test_a_refused_file_load_still_knows_which_youtube_session_it_left(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    port._device = "tv"
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: status())
    monkeypatch.setattr(yt, "launch", lambda cast, video, read, cancel: read())
    assert port.load(ITEM)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe",
                        lambda *a, **k: SimpleNamespace(duration=10.0, path=None, title=""))

    def refuse():
        raise RuntimeError("refused")

    monkeypatch.setattr(port, "_session_factory", refuse)
    quits = []
    port._cast = SimpleNamespace(quit_app=lambda: quits.append(True))
    assert not port.load("local.mkv")
    assert not port.taken_over()  # our own file receiver must not read as a takeover
    assert port.end_youtube(True) and quits == [True]


@pytest.mark.parametrize("command", ["on_next", "step"])
def test_next_pressed_as_the_queue_advances_does_not_skip_an_item(command):
    work = []
    owner = headless_owner.HeadlessOwner(port=FakeReceiver(), spawn=work.append,
                                         settings=lambda: {"autonext": True})
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda _: None)
    host._enqueue(["/m/a.wav", "/m/b.wav", "/m/c.wav"])
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"]
    work.pop()()
    owner._advance_locked(owner._port, "/m/b.wav", 0)  # a.wav finished
    if command == "step":
        work.pop()()  # a fast LOAD: settled before the press arrives
        owner.step(1)
    else:
        host.on_next()
    assert owner.snapshot()["playback"]["item"] == "/m/b.wav"


def test_next_well_after_an_advance_still_skips():
    owner = headless_owner.HeadlessOwner(port=FakeReceiver())
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda _: None)
    host._enqueue(["/m/a.wav", "/m/b.wav", "/m/c.wav"])
    owner._advance_locked(owner._port, "/m/b.wav", 0)
    owner._advanced_at -= 60.0
    host.on_next()
    assert owner.snapshot()["playback"]["item"] == "/m/c.wav"


def test_a_quiet_push_feed_is_read_while_a_short_end_is_held(monkeypatch):
    read = threading.Event()
    push = SimpleNamespace(select=lambda *a: True, close=lambda: None)
    monkeypatch.setattr(receiver_status_feed.castctl, "supports_push_status", lambda: True)
    monkeypatch.setattr(receiver_status_feed.castctl, "CastStatusWatch", lambda cb: push)
    watch = SimpleNamespace(short_end_held=True, item=ITEM, bind_feed=lambda _: None,
                            retire_feed=lambda _: None, feed=lambda info, feed_token: read.set())
    feed = receiver_status_feed.StatusFeed(watch, confirm_interval=0.01, info=lambda _: CLIP_DONE)
    feed.start("tv")
    try:
        assert read.wait(5.0)
    finally:
        feed.close()
