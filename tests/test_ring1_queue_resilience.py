"""One bad item or one removal never stops the queue (#9561)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import cast_receiver_youtube
import headless_owner
import headless_portal
import native_youtube as yt
from test_headless_owner import FakeReceiver
from test_ring1_native_youtube import ITEM, Status, status

LOCAL = ["a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4"]


class Receiver(FakeReceiver):
    NATIVE_YOUTUBE = True

    def __init__(self, bad=(), taken=False):
        super().__init__()
        self.bad, self.taken, self.closed = set(bad), taken, 0

    def load(self, media):
        self.calls.append(("load", media))
        return media not in self.bad

    def taken_over(self):
        return self.taken

    def end_youtube(self, *_):
        self.closed += 1
        self.calls.append(("close", None))


def room(items, *, bad=(), taken=False, spawn=False):
    receiver, statuses, jobs = Receiver(bad, taken), [], []
    owner = headless_owner.HeadlessOwner(
        port=receiver, settings=lambda: {"autonext": True},
        status=lambda cb: statuses.append(Status(cb)) or statuses[-1],
        **({"spawn": lambda work: jobs.append(work) or True} if spawn else {}))
    for item in items:
        assert owner.handle("queue.add", {"media": item})["accepted"]

    def drain():
        while jobs:
            jobs.pop(0)()
    return owner, receiver, statuses, drain


def finish_first(owner, statuses, drain, first):
    assert owner.handle("play", {"media": first})["accepted"]
    drain()
    watch = statuses[0].watch
    watch.note_length(ITEM, 25.0)
    watch.feed(status())
    watch.feed(status("IDLE", idle_reason="FINISHED"))
    drain()


def loads(receiver):
    return [call[1] for call in receiver.calls if call[0] == "load"]


def trail(receiver):
    """LOADs and YouTube closes, in order (#9710 closes the app before a file)."""
    return [call[1] or call[0] for call in receiver.calls if call[0] in ("load", "close")]


@pytest.mark.parametrize("spawn", [False, True], ids=["inline", "worker"])
def test_a_refused_item_is_skipped(spawn):
    owner, receiver, statuses, drain = room([ITEM, *LOCAL[:2]], bad=["a.mp4"], spawn=spawn)
    finish_first(owner, statuses, drain, ITEM)
    playback = owner.snapshot()["playback"]
    assert trail(receiver) == [ITEM, "close", "a.mp4", "b.mp4"]
    assert (playback["item"], playback["status"]) == ("b.mp4", "playing")


@pytest.mark.parametrize("spawn", [False, True], ids=["inline", "worker"])
@pytest.mark.parametrize("items, tried", [(LOCAL, 3), (LOCAL[:1], 1)], ids=["bounded", "queue ends"])
def test_skipping_stops_and_closes_youtube(spawn, items, tried):
    owner, receiver, statuses, drain = room([ITEM, *items], bad=items, spawn=spawn)
    finish_first(owner, statuses, drain, ITEM)
    assert loads(receiver) == [ITEM, *items[:tried]]
    assert owner.snapshot()["playback"]["status"] == "idle"
    assert receiver.closed == 1 and owner.last_error


def test_a_refused_item_a_person_chose_is_only_reported():
    owner, receiver, _statuses, _drain = room(LOCAL[:2], bad=["a.mp4"])
    assert not owner.handle("play", {"media": "a.mp4"})["accepted"]
    assert loads(receiver) == ["a.mp4"] and not receiver.closed


def test_nothing_is_skipped_onto_a_tv_someone_else_took():
    owner, receiver, statuses, drain = room([ITEM, *LOCAL[:2]], bad=["a.mp4"], taken=True)
    finish_first(owner, statuses, drain, ITEM)
    assert trail(receiver) == [ITEM, "close", "a.mp4"]  # closed on finish, nothing after


def test_a_close_that_did_not_happen_is_asked_again_when_the_queue_gives_up():
    owner, receiver, statuses, drain = room([ITEM, LOCAL[0]], bad=LOCAL[:1])
    close = receiver.end_youtube
    receiver.end_youtube = lambda *_: close() or False
    finish_first(owner, statuses, drain, ITEM)
    assert trail(receiver) == [ITEM, "close", "a.mp4", "close"]


def test_next_after_removing_the_playing_item_uses_its_successor():
    owner, receiver, _statuses, _drain = room(LOCAL[:3])
    assert owner.handle("play", {"media": "a.mp4"})["accepted"]
    owner.room.command({"kind": "remove", "key": "k1", "item": "a.mp4"})
    assert owner.step(-1)["reason"] == "no_such_item"
    assert owner.step(1)["accepted"]
    assert loads(receiver) == ["a.mp4", "b.mp4"]


def test_the_page_next_button_uses_the_successor_too():
    owner, _receiver, _statuses, _drain = room(LOCAL[:3])
    assert owner.handle("play", {"media": "a.mp4"})["accepted"]
    owner.room.command({"kind": "remove", "key": "k1", "item": "a.mp4"})
    cast = []
    portal = SimpleNamespace(owner=owner, queue=LOCAL[1:3], now_playing="a.mp4",
                             _cast_path=lambda path, start: cast.append(path))
    headless_portal.HeadlessPortalHost._step(portal, 1)
    assert cast == ["b.mp4"]


class YouTubePort(cast_receiver_youtube.CastReceiverYouTubeMixin):
    def __init__(self, info):
        self.info, self.quits, self._device, self._youtube_session = info, [], "tv", None
        self._left_youtube = (status()["content_id"], "receiver-1", "1")
        self._cast = self
        self._own_backend = lambda name: lambda device, timeout: self.info

    def quit_app(self):
        self.quits.append(True)


@pytest.mark.parametrize("info, taken", [
    (status(), False), (status(receiver="receiver-2"), True),
    ({"app_id": "CC1AD845"}, True), ({"app_id": None}, False), ({"app_id": yt.APP}, True),
])
def test_the_port_closes_only_the_app_session_it_used(info, taken):
    port = YouTubePort(info)
    assert port.taken_over() is taken
    assert port.end_youtube() is (info.get("app_id") == yt.APP and not taken)
