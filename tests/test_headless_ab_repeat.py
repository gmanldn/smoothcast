"""Headless room A-B repeat (#9611): marks, the seek back to A and when it is dropped."""
from __future__ import annotations

import itertools
from pathlib import Path
from types import MethodType, SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import headless_owner
from cast_receiver_external import CastReceiverExternalMixin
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
    port, ticks, seconds = Port(), [], itertools.count()
    owner = headless_owner.HeadlessOwner(
        port=port, schedule=schedule or (lambda delay, work: ticks.append(work) or (lambda: None)),
        clock=lambda: next(seconds) * 10.0)  # every look is well clear of the last return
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


def finish(owner):
    owner._apply_status(receiver_watch.WatchEvent(
        receiver_watch.FINISHED, "/m/film.mp4", "", owner._load_generation), owner._load_generation)


def test_a_refused_stop_still_ends_the_loop():
    owner, port = build()
    mark(owner, port, 10.0, 100.0)
    port.stop = lambda: False
    assert not owner.handle("stop", {})["accepted"]
    port.at, loads = 100.0, len(port.loads)
    owner.ab_repeat_tick()
    finish(owner)
    assert port.seeks == [] and len(port.loads) == loads and view(owner) == (None, None)


def test_unknown_length_at_finish_does_not_reload_a_mid_file_loop():
    owner, port = build()
    mark(owner, port)
    port.length, loads = 0.0, len(port.loads)
    finish(owner)
    assert len(port.loads) == loads


def test_a_receiver_that_ends_again_at_once_is_not_reloaded_forever():
    owner, port = build()
    mark(owner, port, 10.0, 100.0)
    loads = len(port.loads)
    finish(owner)
    finish(owner)
    assert len(port.loads) == loads + 1 and view(owner) == (None, None)


def test_each_full_pass_to_the_end_replays_again():
    owner, port = build()
    mark(owner, port, 10.0, 100.0)
    loads = len(port.loads)
    finish(owner)
    port.at = 50.0
    owner.ab_repeat_tick()
    finish(owner)
    assert len(port.loads) == loads + 2


def test_a_paused_room_is_not_resumed_by_a_stale_playing_sample():
    owner, port = build()
    mark(owner, port)
    owner.handle("pause", {})
    port.state, port.reload, port.at, loads = "PLAYING", True, 20.0, len(port.loads)
    owner.ab_repeat_tick()
    assert port.seeks == [] and len(port.loads) == loads


@pytest.mark.parametrize("reload", [False, True])
def test_a_tiny_loop_is_refused(reload):
    owner, port = build()
    port.reload, port.at = reload, 10.0
    owner.handle("ab_repeat", {"op": "mark_a"})
    port.at = 10.4
    reply = owner.handle("ab_repeat", {"op": "mark_b"})
    assert not reply["accepted"] and "at least" in reply["message"] and view(owner) == (10.0, None)


def test_returns_to_a_are_spaced_even_if_the_receiver_ignores_them():
    owner, port = build()
    now = [100.0]
    owner._clock = lambda: now[0]
    mark(owner, port)
    for at in (20.0, 15.0, 20.0, 15.0, 20.0):
        port.at = at
        owner.ab_repeat_tick()
    assert port.seeks == [10.0]
    now[0] += 3.0
    owner.ab_repeat_tick()
    assert port.seeks == [10.0, 10.0]


def test_a_restarting_loop_loads_once_per_pass():
    owner, port = build()
    mark(owner, port)
    port.reload, loads = True, len(port.loads)
    for _lap in range(3):
        port.at = 20.0
        owner.ab_repeat_tick()
        owner.ab_repeat_tick()
        port.at = 15.0
        owner.ab_repeat_tick()
    assert len(port.loads) == loads + 3 and port.seeks == []


def test_no_return_when_the_receiver_no_longer_holds_our_media():
    owner, port = build()
    mark(owner, port)
    port.still_ours = lambda: False
    port.at = 20.0
    owner.ab_repeat_tick()
    assert port.seeks == [] and view(owner) == (10.0, 20.0)


def test_casting_the_same_file_again_starts_unmarked():
    owner, port = build()
    mark(owner, port)
    owner.handle("play", {"media": "/m/film.mp4"})
    assert view(owner) == (None, None)


@pytest.mark.parametrize("end", [lambda o: o.begin_shutdown(), lambda o: o.detach()])
def test_shutdown_and_detach_cancel_the_timer(end):
    cancelled = []
    owner, port = build(lambda delay, work: lambda: cancelled.append(work))
    mark(owner, port)
    end(owner)
    assert owner.ab_repeat_tick in cancelled


@pytest.mark.parametrize("content,expected", [("http://h/film", True), ("http://x/other", False),
                                              (None, False)])
def test_receiver_port_confirms_only_its_own_stream(content, expected):
    port = SimpleNamespace(
        _loaded=SimpleNamespace(is_set=lambda: True), _device="tv", _youtube_session=None,
        _session=SimpleNamespace(state=SimpleNamespace(mode="transcode", stream_url="http://h/film")),
        _own_backend=lambda name: lambda device, timeout: {"content_id": content})
    assert CastReceiverExternalMixin.still_ours(port) is expected
