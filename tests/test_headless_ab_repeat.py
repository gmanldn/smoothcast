"""Headless room A-B repeat (#9611): marks, the seek back to A and when it is dropped."""
from __future__ import annotations

from pathlib import Path
from types import MethodType, SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import headless_owner
import receiver_watch
from headless_portal_ops import HeadlessOpsMixin
from portal_errors import PortalRequestError


class Port:
    name = "tv"

    def __init__(self):
        self.seeks, self.loads = [], []
        self.at, self.state, self.length = 0.0, "PLAYING", 100.0
        self.reload = self.refuse = self.taken = False

    def load(self, media, start=0.0):
        self.loads.append((media, start))
        self.at = start
        return True

    def seek(self, position):
        self.seeks.append(position)
        if not self.refuse:
            self.at = position
        return not self.refuse

    def reload_at_seek(self, position):
        return self.reload

    def pause(self):
        self.state = "PAUSED"
        return True

    def stop(self):
        return True

    def playback_display(self, media):
        return self.at, 1.0, self.state

    def duration_for(self, media):
        return self.length

    def taken_over(self):
        return self.taken


def build(schedule=None):
    port, ticks = Port(), []
    owner = headless_owner.HeadlessOwner(
        port=port, schedule=schedule or (lambda delay, work: ticks.append(work) or (lambda: None)))
    owner.handle("play", {"media": "/m/film.mp4"})
    return owner, port


def mark(owner, port, a=10.0, b=20.0):
    port.at = a
    assert owner.handle("ab_repeat", {"op": "mark_a"})["accepted"]
    port.at = b
    assert owner.handle("ab_repeat", {"op": "mark_b"})["accepted"]


def view(owner):
    return owner.ab_repeat_view()["a"], owner.ab_repeat_view()["b"]


def test_seeks_back_to_a_once_at_b_and_again_next_time_round():
    owner, port = build()
    mark(owner, port)
    owner.ab_repeat_tick()
    assert port.seeks == [10.0]
    port.at = 20.5  # a stale sample before the seek lands
    owner.ab_repeat_tick()
    assert port.seeks == [10.0]
    port.at = 10.0
    owner.ab_repeat_tick()
    port.at = 15.0
    owner.ab_repeat_tick()
    port.at = 20.0
    owner.ab_repeat_tick()
    assert port.seeks == [10.0, 10.0]


def test_timer_is_armed_only_once_both_marks_are_set_and_sooner_near_b():
    delays = []
    owner, port = build(lambda delay, work: delays.append(delay) or (lambda: None))
    port.at = 10.0
    owner.handle("ab_repeat", {"op": "mark_a"})
    assert delays == []
    port.at = 20.0
    owner.handle("ab_repeat", {"op": "mark_b"})
    port.at = 19.9
    owner.ab_repeat_tick()
    assert delays[-1] == pytest.approx(0.1)


@pytest.mark.parametrize("state", ["PAUSED", "BUFFERING"])
def test_no_seek_unless_confirmed_playing(state):
    owner, port = build()
    mark(owner, port)
    port.state = state
    owner.ab_repeat_tick()
    assert port.seeks == [] and view(owner) == (10.0, 20.0)


def test_a_restart_at_a_keeps_the_loop():
    owner, port = build()
    mark(owner, port)
    port.reload = True
    owner.ab_repeat_tick()
    assert port.loads[-1] == ("/m/film.mp4", 10.0) and port.seeks == []
    assert view(owner) == (10.0, 20.0)


def test_item_finishing_replays_from_a():
    owner, port = build()
    mark(owner, port, 10.0, 100.0)
    owner._apply_status(receiver_watch.WatchEvent(
        receiver_watch.FINISHED, "/m/film.mp4", "", owner._load_generation), owner._load_generation)
    assert port.loads[-1] == ("/m/film.mp4", 10.0)
    assert view(owner) == (10.0, 100.0)


@pytest.mark.parametrize("b,stopped", [(100.0, True), (20.0, False)])
def test_a_tv_stop_or_a_mid_file_b_never_reloads_on_finish(b, stopped):
    owner, port = build()
    mark(owner, port, 10.0, b)
    loads = len(port.loads)
    owner._apply_status(receiver_watch.WatchEvent(
        receiver_watch.FINISHED, "/m/film.mp4", "", owner._load_generation,
        stopped_at_receiver=stopped), owner._load_generation)
    assert len(port.loads) == loads and view(owner) == (None, None)


def test_refused_seek_drops_the_loop_and_says_so():
    owner, port = build()
    mark(owner, port)
    port.refuse = True
    owner.ab_repeat_tick()
    assert view(owner) == (None, None) and "A–B repeat stopped" in owner.last_error


@pytest.mark.parametrize("change", [
    lambda owner: owner.handle("stop", {}),
    lambda owner: owner.handle("play", {"media": "/m/other.mp4"}),
    lambda owner: owner.detach(),
])
def test_stop_new_item_and_detach_drop_the_loop(change):
    owner, port = build()
    mark(owner, port)
    change(owner)
    port.at = 50.0
    owner.ab_repeat_tick()
    assert port.seeks == [] and view(owner) == (None, None)


def test_stop_then_replay_of_the_same_item_starts_without_marks():
    owner, port = build()
    mark(owner, port)
    owner.handle("stop", {})
    owner.handle("play", {"media": "/m/film.mp4"})
    assert view(owner) == (None, None)


@pytest.mark.parametrize("takeover", ["external", "port"])
def test_another_senders_cast_is_never_marked_or_moved(takeover):
    owner, port = build()
    mark(owner, port)
    if takeover == "port":
        port.taken = True
    else:
        owner.external = SimpleNamespace(active=lambda name=None: True)
    port.at = 50.0
    owner.ab_repeat_tick()
    assert port.seeks == [] and view(owner) == (None, None)
    assert not owner.handle("ab_repeat", {"op": "mark_a"})["accepted"]


def test_unknown_length_is_not_loopable():
    owner, port = build()
    port.length = 0.0
    assert owner.handle("ab_repeat", {"op": "mark_a"})["reason"] == "not_seekable"


def test_room_route_takes_the_dispatched_payload():
    owner, port = build()
    host = SimpleNamespace(owner=owner, _publish_portal_status=lambda: None)
    host._ab_repeat = MethodType(HeadlessOpsMixin._ab_repeat, host)

    def route(payload):
        return HeadlessOpsMixin._portal_route(host, "ab_repeat", payload, None, None)

    port.at = 10.0
    assert "0:10" in route({"action": "ab_repeat", "op": "mark_a"})
    port.at = 5.0
    with pytest.raises(PortalRequestError, match="Mark B after A"):
        route({"op": "mark_b"})
    with pytest.raises(PortalRequestError):
        route({"op": "bogus"})
