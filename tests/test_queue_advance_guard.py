"""The queue never plays something nobody chose, and never drops a choice (#9806)."""
from __future__ import annotations

import pytest

import headless_owner as ho
import receiver_watch as rw


class Receiver:
    name = "fake-tv"

    def __init__(self):
        self.ok, self.loads = True, []

    def load(self, media, *_args, **_kwargs):
        self.loads.append(media)
        return self.ok

    def stop(self): return self.ok
    def pause(self): return self.ok
    def resume(self): return self.ok
    def seek(self, position): return self.ok
    def set_volume(self, level): return self.ok


def _owner(*items, **settings):
    tv = Receiver()
    owner = ho.HeadlessOwner(port=tv, settings=lambda: {"autonext": True, **settings})
    for item in items:
        assert owner.handle("queue.add", {"media": item})["accepted"]
    return owner, tv


def _play(owner, item):
    assert owner.handle("play", {"media": item})["accepted"]


def _finish(owner, item):
    owner._apply_status(rw.WatchEvent(rw.FINISHED, item), owner._load_generation)


def _remove(owner, item):
    assert owner.room.command({"kind": "remove", "key": f"rm-{item}", "item": item})["ok"]


def _playing(owner):
    state = owner.room.snapshot()["playback"]
    return state["item"] if state["status"] != "idle" else None


def test_an_unconfirmed_stop_never_starts_the_next_item():
    owner, tv = _owner("a", "b")
    _play(owner, "a")
    tv.ok = False
    assert not owner.handle("stop", {})["accepted"]
    tv.ok = True
    _finish(owner, "a")
    assert tv.loads == ["a"] and _playing(owner) is None


def test_resuming_after_an_unconfirmed_stop_keeps_the_queue_going():
    owner, tv = _owner("a", "b")
    _play(owner, "a")
    assert owner.handle("pause", {})["accepted"]
    tv.ok = False
    owner.handle("stop", {})
    tv.ok = True
    assert owner.handle("resume", {})["accepted"]
    _finish(owner, "a")
    assert _playing(owner) == "b"


def test_next_after_a_persons_own_cast_is_not_swallowed():
    owner, _tv = _owner("a", "b", "c")
    _play(owner, "a")
    _finish(owner, "a")  # the queue moves on to b by itself
    _play(owner, "a")
    assert owner.step(1)["accepted"]
    assert _playing(owner) == "b"


def test_next_meant_for_the_item_just_left_is_still_swallowed():
    owner, _tv = _owner("a", "b", "c")
    _play(owner, "a")
    _finish(owner, "a")
    owner.step(1)
    assert _playing(owner) == "b"


def test_what_is_added_after_removing_the_last_playing_item_still_plays():
    owner, _tv = _owner("a", "b", "c")
    _play(owner, "c")
    _remove(owner, "c")
    owner.handle("queue.add", {"media": "d"})
    _finish(owner, "c")
    assert _playing(owner) == "d"


def test_repeat_all_wraps_after_removing_the_last_playing_item():
    owner, _tv = _owner("a", "b", "c", loop_all=True)
    _play(owner, "c")
    _remove(owner, "c")
    _finish(owner, "c")
    assert _playing(owner) == "a"


def test_casting_a_long_removed_item_does_not_revive_its_old_neighbour():
    owner, tv = _owner("a", "x", "b")
    _remove(owner, "a")  # removed while idle
    _play(owner, "a")
    _finish(owner, "a")
    assert tv.loads == ["a"] and _playing(owner) is None


def _status(state, content="http://host/a", app="CC1AD845", session="s1", **extra):
    return {"player_state": state, "content_id": content, "app_id": app,
            "receiver_session_id": session, **extra}


@pytest.mark.parametrize("app, session", [("OTHER", "s2"), ("OTHER", "s1"), ("CC1AD845", "s2")])
def test_another_apps_cast_without_a_content_id_is_never_taken_as_our_finish(app, session):
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.arm("a", generation=1, require_content_identity=True)
    assert watch.bind_content("http://host/a", generation=1)
    watch.feed(_status("PLAYING"))
    watch.feed(_status("PLAYING", "", app, session))
    watch.feed(_status("IDLE", "", app, session, idle_reason="FINISHED"))
    assert [event.kind for event in events] == [rw.LOST]


def test_our_own_finish_without_a_content_id_still_advances():
    events = []
    watch = rw.ReceiverWatch(events.append)
    watch.arm("a", generation=1, require_content_identity=True)
    watch.bind_content("http://host/a", generation=1)
    watch.feed(_status("PLAYING"))
    watch.feed(_status("IDLE", "", idle_reason="FINISHED"))
    assert [event.kind for event in events] == [rw.FINISHED]
