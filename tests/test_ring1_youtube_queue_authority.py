"""Only the SmoothCast queue decides what follows a YouTube video (#9372)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import cast_receiver_port
import headless_owner
import headless_portal
import native_youtube as yt
import receiver_watch as rw
import youtube_playhead
from test_ring1_native_youtube import ITEM, OTHER, NativeReceiver, Status, status

SECOND = "sc-youtube:" + "B" * 11
FILM = 600.0


def at(position, duration=FILM, state="PLAYING", **extra):
    return status(state, current_time=position, duration=duration, **extra)


def pick(position=0.0, **extra):
    """What the TV shows when a different video is loaded."""
    return status(video=OTHER, media=2, current_time=position, duration=200.0, **extra)


NEAR_END = [at(1), at(595)]
UP_NEXT = {
    "finished": [at(600, state="IDLE", idle_reason="FINISHED")],
    "autoplay without idle": [pick()],
    "autoplay buffering": [status("BUFFERING", video=OTHER, media=2)],
    "same app session, same media session": [status(video=OTHER)],
    "idle without reason": [at(600, state="IDLE")],
    "interrupted by up-next": [at(600, state="IDLE", idle_reason="INTERRUPTED")],
    "replayed by the app": [at(0, media=2)],
    "clock reset while buffering": [at(0, state="BUFFERING"), pick()],
    "finished then autoplay, redelivered": [status("IDLE", idle_reason="FINISHED"), pick(),
                                            status("IDLE", idle_reason="FINISHED")],
}


class NotingStatus(Status):
    def note_length(self, item, seconds):
        self.watch.note_length(item, seconds)


class Room:
    def __init__(self, items, autonext, length=FILM):
        self.receiver, self.statuses = NativeReceiver(), []
        self.ended = []
        self.receiver.end_youtube = lambda *_: self.ended.append(True)
        self.owner = headless_owner.HeadlessOwner(
            port=self.receiver, settings=lambda: {"autonext": autonext},
            status=lambda cb: self.statuses.append(NotingStatus(cb)) or self.statuses[-1])
        for item in items:
            assert self.owner.handle("queue.add", {"media": item})["accepted"]
        assert self.owner.handle("play", {"media": items[0]})["accepted"]
        if length:
            self.owner.note_length(items[0], length)  # as the room status does

    def feed(self, *samples):
        for info in samples:
            self.statuses[0].watch.feed(info)

    @property
    def playing(self):
        playback = self.owner.snapshot()["playback"]
        return None if playback["status"] == "idle" else playback["item"]

    @property
    def loads(self):
        return [media for name, media in self.receiver.calls if name == "load"]


# Catalogue length: exact, unknown (oEmbed gives none), or a little off either way.
LENGTHS = [FILM, None, FILM + 20, FILM - 20]


@pytest.mark.parametrize("length", LENGTHS)
@pytest.mark.parametrize("autonext", [True, False])
@pytest.mark.parametrize("ending", UP_NEXT.values(), ids=UP_NEXT)
def test_the_queue_follows_our_video_exactly_once(ending, autonext, length, request):
    if length is None and ending in (UP_NEXT["replayed by the app"],):
        pytest.skip("a replay of the same video is only recognised with a catalogue length")
    room = Room([ITEM, SECOND, "local.mkv"], autonext, length)
    room.feed(*NEAR_END, *ending)
    assert room.loads == [ITEM, SECOND] and room.playing == SECOND and not room.ended


@pytest.mark.parametrize("ending", UP_NEXT.values(), ids=UP_NEXT)
def test_an_empty_queue_closes_the_app_instead_of_autoplaying(ending):
    room = Room([ITEM], False)
    room.feed(*NEAR_END, *ending)
    assert room.loads == [ITEM] and room.playing is None and room.ended == [True]


@pytest.mark.parametrize("deliberate", [
    pick(), status("PLAYING", video=OTHER), at(300, media=2),
    {"app_id": "CC1AD845", "player_state": "UNKNOWN"},
], ids=["video picked on the phone", "same session", "new media session", "another app"])
@pytest.mark.parametrize("length", LENGTHS)
def test_something_started_mid_video_is_left_alone(deliberate, length):
    room = Room([ITEM, SECOND], True, length)
    room.feed(at(1), at(300), deliberate)
    assert room.loads == [ITEM] and room.playing is None and not room.ended


@pytest.mark.parametrize("samples", [
    [at(1), at(592), pick()],
    [at(1), at(595, state="PAUSED"), pick()],
], ids=["picked with seconds to spare", "picked while paused near the end"])
def test_a_video_picked_near_the_end_is_left_alone(samples):
    room = Room([ITEM, SECOND], True)
    room.feed(*samples)
    assert room.loads == [ITEM] and room.playing is None and not room.ended


def test_up_next_after_a_pause_at_the_very_end_still_follows_the_queue():
    room = Room([ITEM, SECOND], True)
    room.feed(at(1), at(599, state="PAUSED"), pick())
    assert room.loads == [ITEM, SECOND] and room.playing == SECOND


def test_a_new_app_session_after_the_end_is_left_alone():
    room = Room([ITEM, SECOND], True)
    room.feed(*NEAR_END, pick(receiver="receiver-2"))
    assert room.loads == [ITEM] and not room.ended


ADVERTS = {
    "pre-roll": [at(0, 6), at(5, 6), at(0), at(100)],
    "pre-roll, then a new media session": [at(0, 6), at(5, 6), at(0, media=2)],
    "pre-roll, idle without reason": [at(0, 6), at(6, 6, "IDLE"), at(0)],
    "pre-roll finishing": [at(0, 6), at(6, 6, "IDLE", idle_reason="FINISHED"), at(0)],
    "30s pre-roll, idle": [at(0, 30), at(25, 30, "IDLE"), at(0)],
    "previous video's length first": [at(0, 6174), at(1, 225), at(200, 225)],
    "mid-roll": [at(300), at(0, 15), at(14, 15), at(301)],
    "mid-roll finishing": [at(300), at(14, 15), at(15, 15, "IDLE", idle_reason="FINISHED"), at(301)],
    "no length": [at(300), at(301, None)],
    "buffering": [at(300), at(0, state="BUFFERING")],
}


@pytest.mark.parametrize("samples", ADVERTS.values(), ids=ADVERTS)
@pytest.mark.parametrize("length", LENGTHS)
def test_adverts_never_advance_or_lose_the_video(samples, length):
    room = Room([ITEM, SECOND], True, length)
    # A media session renewed by an advert is still our video (#9465): never an advance.
    room.feed(*samples)
    assert room.loads == [ITEM] and room.playing == ITEM and not room.ended


@pytest.mark.parametrize("ending, loads", [
    ([at(600, state="IDLE", idle_reason="FINISHED")], [ITEM, SECOND]),
    ([pick()], [ITEM]),
], ids=["finished still advances", "a video changed mid-way stays unconfirmed"])
def test_without_a_catalogue_length_only_a_finish_advances(ending, loads):
    room = Room([ITEM, SECOND], False, length=None)
    room.feed(at(1), at(300), *ending)
    assert room.loads == loads


def test_a_video_picked_during_an_advert_of_unknown_length_is_left_alone():
    room = Room([ITEM, SECOND], True, length=None)
    room.feed(at(0, 15), at(13, 15), pick())
    assert room.loads == [ITEM] and room.playing is None


def test_an_advert_in_a_new_session_keeps_the_video_of_unknown_length():
    room = Room([ITEM, SECOND], True, length=None)
    room.feed(at(0, 15), at(14, 15), at(15, 15, "IDLE", idle_reason="FINISHED"), at(1, media=2))
    assert room.loads == [ITEM] and room.playing == ITEM
    room.feed(at(595, media=2), status(video=OTHER, media=3, current_time=0.0, duration=200.0))
    assert room.loads == [ITEM, SECOND]


@pytest.mark.parametrize("length", LENGTHS)
def test_a_catalogue_length_arriving_late_still_follows_the_queue(length):
    room = Room([ITEM, SECOND], True, length=None)
    room.feed(at(1), at(300))
    if length:
        room.owner.note_length(ITEM, length)
    room.feed(at(595), pick())
    assert room.loads == [ITEM, SECOND]


def test_late_status_of_the_previous_video_does_not_disturb_the_next():
    room = Room([ITEM, SECOND], True)
    room.feed(*NEAR_END, status("IDLE", idle_reason="FINISHED"))
    second = status(video="B" * 11, media=3)
    room.feed(second, status("IDLE", idle_reason="FINISHED"), at(600), second)
    assert room.loads == [ITEM, SECOND] and room.playing == SECOND


def test_playhead_projects_sparse_status_and_ignores_redelivery():
    now = [0.0]
    head = youtube_playhead.Playhead(clock=lambda: now[0])
    head.note(FILM)
    head.observe(at(0, status_stamp=1.0))
    now[0] = 595.0
    head.observe(at(0, status_stamp=1.0))  # a volume change republishes it
    assert head.ended()
    head.observe(at(100, state="PAUSED", status_stamp=2.0))
    now[0] = 5000.0
    assert not head.ended()


def test_watch_on_another_item_is_unaffected():
    watch = rw.ReceiverWatch(lambda event: None)
    watch.arm("local.mkv")
    assert watch.feed({"player_state": "PLAYING", "content_id": "x"}) is None


@pytest.mark.parametrize("info, closed", [
    (status(), True), (status("IDLE"), True), (pick(), False), (status("BUFFERING", video=OTHER), False),
    (pick(receiver="receiver-2"), False), ({"app_id": "CC1AD845"}, False), (None, False),
])
def test_cast_port_closes_only_our_youtube_app_session(monkeypatch, info, closed):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    quits = []
    port._cast = type("Cast", (), {"quit_app": lambda _self: quits.append(1)})()
    port._youtube_session = yt.session(status())
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: info)
    assert port.end_youtube() is closed and bool(quits) is closed
    # Once our video ran out, another one in our app session is the app's up-next.
    up_next = bool(info and info.get("receiver_session_id") == "receiver-1" and info.get("content_id"))
    assert port.end_youtube(up_next=True) is (closed or up_next)


def real_close(room, monkeypatch, shows):
    """Give the room the cast port's own end_youtube over a TV that shows ``shows``."""
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    quits = []
    port._cast = type("Cast", (), {"quit_app": lambda _self: quits.append(1)})()
    port._youtube_session = yt.session(status())
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: shows)
    room.receiver.end_youtube = port.end_youtube
    return quits


@pytest.mark.parametrize("samples", [
    [*NEAR_END, pick()],
    [*NEAR_END, status("BUFFERING", video=OTHER, media=2)],
    [*NEAR_END, at(600, state="IDLE", idle_reason="FINISHED")],
], ids=["watch sees autoplay", "autoplay buffering", "autoplay already on the TV at the close"])
def test_an_empty_queue_stops_the_autoplay_video_on_the_tv(monkeypatch, samples):
    room = Room([ITEM], False)
    quits = real_close(room, monkeypatch, pick())
    room.feed(*samples)
    assert room.playing is None and quits == [1]


@pytest.mark.parametrize("samples, shows", [
    ([at(1), at(592), pick()], pick()),
    ([at(1), at(595, state="PAUSED"), pick()], pick()),
    ([at(1), at(592), at(600, state="IDLE", idle_reason="FINISHED")], None),
    ([*NEAR_END, at(600, state="IDLE", idle_reason="FINISHED")], {"app_id": yt.APP, "player_state": "PLAYING",
                                                           "receiver_session_id": "receiver-1"}),
    ([at(1), at(592), at(600, state="IDLE", idle_reason="FINISHED")], pick()),
    ([*NEAR_END, pick()], pick(receiver="receiver-2")),
], ids=["picked outside the window", "picked while paused", "tv unreadable", "unidentified playback",
        "our end was outside the window", "another app session"])
def test_an_empty_queue_leaves_what_it_cannot_call_autoplay(monkeypatch, samples, shows):
    room = Room([ITEM], False)
    quits = real_close(room, monkeypatch, shows)
    room.feed(*samples)
    assert not quits


def test_room_status_hands_the_catalogue_length_to_the_watch():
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
    with pytest.raises(StopIteration):
        headless_portal.HeadlessPortalHost.status(host)
    assert calls == [("note", ITEM, FILM), ("read", ITEM)]


def test_the_daemon_status_feed_forwards_the_length():
    status_feed = rw.ReceiverStatus(lambda event: None)
    status_feed.watch.arm(ITEM)
    status_feed.note_length(ITEM, FILM)
    assert status_feed.watch._head.known == FILM
