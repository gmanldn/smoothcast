"""Cast agent slice 2 command semantics on a fake clock (#4038, design #3989).

``test_cast_agent.py`` proves the real process and socket. This file drives the same
``cast_agent.Agent`` in-process with a controllable clock, so every rule that keeps
playback alive through an update can be checked exactly and quickly: sessions outlive
clients, only ``stop`` or the agent stopping sends STOP, drain never cuts a cast, and
every reply and event stays inside the slice-1 wire contract.
"""
from __future__ import annotations

import itertools
import os
import random
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_agent  # noqa: E402
import cast_agent_protocol as proto  # noqa: E402

SHA = "a" * 40


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Rig:
    """An ``Agent`` plus a client that sends only what the wire contract would accept."""

    def __init__(self, journal=None) -> None:
        self.clock = Clock()
        self.agent = cast_agent.Agent(journal=journal, clock=self.clock)
        self._ops = itertools.count(1)

    def call(self, cmd: str, **args) -> dict:
        if cmd in proto.MUTATING and "op_id" not in args:
            args["op_id"] = f"op{next(self._ops)}"
        parsed = proto.parse_request(proto.request(cmd, args), strict=True)
        return self.agent.handle(parsed[0], parsed[1])

    def ok(self, cmd: str, **args):
        reply = self.call(cmd, **args)
        assert reply["ok"], reply
        return reply["result"]

    def err(self, cmd: str, **args) -> str:
        reply = self.call(cmd, **args)
        assert not reply["ok"], reply
        assert reply["error"]["code"] in proto.ERRORS
        return reply["error"]["code"]

    def play(self, name: str = "tv", duration: float = 600.0, rate: float = 1.0, start: float = 0.0) -> str:
        sid = self.ok("open", receiver=f"fake:{name}", cfg={"rate": rate})["session"]
        self.ok("load", session=sid, media=f"/media/{name}.mkv", start=start, options={"duration": duration})
        return sid

    def run(self, seconds: float, step: float = 0.25) -> None:
        """Advance the clock in steps, ticking as the agent's main loop does."""
        done = 0.0
        while done < seconds - 1e-9:
            self.clock.advance(min(step, seconds - done))
            done += step
            self.agent.tick()

    def status(self, sid: str) -> dict:
        return self.ok("status", session=sid)

    def events(self, since: int = 0) -> list[dict]:
        return self.ok("events_since", seq=since)["events"]

    def names(self, since: int = 0) -> list[str]:
        return [e["event"] for e in self.events(since)]

    def calls(self, sid: str) -> list[str]:
        return self.status(sid)["receiver_calls"]


@pytest.fixture
def rig() -> Rig:
    return Rig()


def _up_next(revision: int, *items: tuple[str, float]) -> dict:
    return {"revision": revision, "items": [
        {"item_id": item_id, "media": f"/media/{item_id}.mkv", "options": {"duration": duration}}
        for item_id, duration in items]}


def _handoff(service: str = "core", operation: str = "op-1") -> dict:
    return {"candidate_sha": SHA, "operation": operation, "service": service,
            "media_epoch": "epoch-1", "worker_instance": "worker-1"}


# -- playback clock ------------------------------------------------------------------


def test_load_starts_playing_at_the_requested_position_and_reports_generation(rig):
    sid = rig.ok("open", receiver="fake:tv")["session"]
    assert rig.status(sid)["state"] == "open" and rig.status(sid)["generation"] == 0
    loaded = rig.ok("load", session=sid, media="/m/a.mkv", start=30.0, options={"duration": 120.0})
    assert loaded == {"generation": 1, "stream_url": "fake://tv/g1"}
    rig.run(5)
    status = rig.status(sid)
    assert status["state"] == "playing" and status["position"] == 35.0 and status["duration"] == 120.0
    assert status["media"] == "/m/a.mkv" and status["receiver_calls"] == ["load"]


def test_pause_freezes_the_clock_and_resume_continues_from_the_same_second(rig):
    sid = rig.play()
    rig.run(10)
    assert rig.ok("pause", session=sid)["position"] == 10.0
    rig.run(50)
    assert rig.status(sid)["position"] == 10.0 and rig.status(sid)["state"] == "paused"
    rig.ok("resume", session=sid)
    rig.run(4)
    assert rig.status(sid)["position"] == 14.0
    assert rig.calls(sid) == ["load", "pause", "resume"]


def test_pause_and_resume_are_idempotent_and_send_nothing_twice(rig):
    sid = rig.play()
    rig.ok("pause", session=sid)
    rig.ok("pause", session=sid)
    rig.ok("resume", session=sid)
    rig.ok("resume", session=sid)
    assert rig.calls(sid) == ["load", "pause", "resume"]
    assert rig.names().count("paused") == 1 and rig.names().count("resumed") == 1


@pytest.mark.parametrize("target, expected", [(42.5, 42.5), (-5.0, 0.0), (9999.0, 600.0)])
def test_seek_lands_exactly_and_clamps_to_the_media(rig, target, expected):
    sid = rig.play()
    rig.run(3)
    assert rig.ok("seek", session=sid, position=target)["position"] == expected
    assert rig.status(sid)["generation"] == 1  # a seek is not a new LOAD


def test_seek_while_paused_stays_paused_at_the_new_position(rig):
    sid = rig.play()
    rig.ok("pause", session=sid)
    rig.ok("seek", session=sid, position=77.0)
    rig.run(20)
    status = rig.status(sid)
    assert status["state"] == "paused" and status["position"] == 77.0


def test_playback_rate_scales_the_fake_clock(rig):
    sid = rig.play(rate=4.0)
    rig.run(10)
    assert rig.status(sid)["position"] == 40.0


def test_restart_at_is_a_new_generation_of_the_same_media(rig):
    sid = rig.play(duration=300.0)
    rig.run(8)
    again = rig.ok("restart_at", session=sid, position=120.0)
    assert again == {"generation": 2, "stream_url": "fake://tv/g2"}
    status = rig.status(sid)
    assert status["position"] == 120.0 and status["media"] == "/media/tv.mkv" and status["duration"] == 300.0
    assert rig.calls(sid) == ["load", "load"]


def test_volume_and_mute_are_clamped_recorded_and_need_no_playback(rig):
    sid = rig.ok("open", receiver="fake:tv")["session"]
    assert rig.ok("set_volume", session=sid, level=0.25)["volume"] == 0.25
    assert rig.ok("set_volume", session=sid, level=7.0)["volume"] == 1.0
    assert rig.ok("set_volume", session=sid, level=-1.0)["volume"] == 0.0
    assert rig.ok("set_muted", session=sid, muted=True)["muted"] is True
    assert rig.calls(sid) == ["set_volume", "set_volume", "set_volume", "set_muted"]


# -- refusals ------------------------------------------------------------------------


def test_transport_on_a_session_that_is_not_playing_is_refused_without_touching_the_receiver(rig):
    sid = rig.ok("open", receiver="fake:tv")["session"]
    for cmd, extra in (("pause", {}), ("resume", {}), ("seek", {"position": 1.0}), ("restart_at", {"position": 1.0})):
        assert rig.err(cmd, session=sid, **extra) == "bad_arguments"
    assert rig.calls(sid) == []


def test_unknown_session_is_reported_for_every_session_command(rig):
    for cmd, extra in (("status", {}), ("load", {"media": "/m"}), ("pause", {}), ("resume", {}),
                       ("seek", {"position": 1.0}), ("set_volume", {"level": 0.5}), ("set_muted", {"muted": True}),
                       ("restart_at", {"position": 1.0}), ("stop", {"send_stop": True}), ("close", {}),
                       ("set_up_next", {"up_next": _up_next(1)})):
        assert rig.err(cmd, session="nope", **extra) == "unknown_session", cmd


@pytest.mark.parametrize("spec", ["cast:Living Room", "dlna:uuid-1", "fake:", "tv"])
def test_this_slice_drives_only_fake_receivers(rig, spec):
    assert rig.err("open", receiver=spec) == "bad_arguments"
    assert not rig.agent.sessions


@pytest.mark.parametrize("rate", [0, 0.05, 101, -1, "fast", True])
def test_a_bad_fake_rate_is_refused(rig, rate):
    assert rig.err("open", receiver="fake:tv", cfg={"rate": rate}) == "bad_arguments"


@pytest.mark.parametrize("duration", [0, -1, 7 * 24 * 3600 + 1, "long", True])
def test_a_bad_duration_is_refused_and_nothing_loads(rig, duration):
    sid = rig.ok("open", receiver="fake:tv")["session"]
    assert rig.err("load", session=sid, media="/m/a.mkv", options={"duration": duration}) == "bad_arguments"
    assert rig.status(sid)["state"] == "open" and rig.calls(sid) == [] and rig.names() == []


def test_one_session_per_receiver_and_a_bounded_number_of_sessions(rig):
    rig.play("tv")
    assert rig.err("open", receiver="fake:tv") == "busy"
    rig.play("kitchen")
    assert rig.agent.live_count() == cast_agent.MAX_LIVE_SESSIONS
    assert rig.err("open", receiver="fake:bedroom") == "busy"


def test_an_ended_session_frees_its_receiver_and_only_a_few_ended_ones_are_kept(rig):
    for _ in range(6):
        sid = rig.play("tv")
        rig.ok("stop", session=sid, send_stop=True)
    ended = [s for s in rig.agent.sessions.values() if s.state == "ended"]
    assert len(ended) <= cast_agent.MAX_ENDED_SESSIONS
    assert rig.status(sid)["ended_reason"] == "stopped"  # the latest one is still inspectable


# -- stop, close and the STOP rule ----------------------------------------------------


def test_stop_sends_stop_once_and_a_repeat_changes_nothing(rig):
    sid = rig.play()
    assert rig.ok("stop", session=sid, send_stop=True)["state"] == "ended"
    assert rig.ok("stop", session=sid, send_stop=True)["state"] == "ended"
    assert rig.calls(sid) == ["load", "stop"]
    assert rig.names().count("ended") == 1


def test_stop_without_send_stop_releases_the_session_and_leaves_the_receiver_alone(rig):
    sid = rig.play()
    status = rig.ok("stop", session=sid, send_stop=False)
    assert status["state"] == "ended" and status["ended_reason"] == "stopped"
    assert rig.calls(sid) == ["load"]


def test_close_is_refused_while_live_and_removes_an_ended_session(rig):
    sid = rig.play()
    assert rig.err("close", session=sid) == "busy"
    rig.ok("pause", session=sid)
    assert rig.err("close", session=sid) == "busy"
    rig.ok("stop", session=sid, send_stop=True)
    assert rig.ok("close", session=sid) == {"session": sid, "closed": True}
    assert rig.err("status", session=sid) == "unknown_session"


def test_only_stop_or_the_agent_stopping_ever_sends_stop(rig):
    sid = rig.play(duration=40.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(1, ("b", 40.0)))
    rig.ok("pause", session=sid)
    rig.ok("resume", session=sid)
    rig.ok("seek", session=sid, position=10.0)
    rig.ok("restart_at", session=sid, position=5.0)
    rig.ok("drain")
    rig.ok("prepare", handoff=_handoff("core"))
    rig.ok("handoff_done", operation="op-1")
    rig.run(120)  # plays out, advances, plays out again
    assert rig.status(sid)["state"] == "ended"
    assert "stop" not in rig.calls(sid)


def test_agent_shutdown_is_the_only_other_path_that_stops_a_live_cast(rig):
    playing, paused, finished = rig.play("a", duration=600.0), rig.play("b", duration=600.0), None
    rig.ok("pause", session=paused)
    rig.agent.shutdown()
    for sid in (playing, paused):
        status = rig.status(sid)
        assert status["state"] == "ended" and status["ended_reason"] == "agent_stopped"
        assert status["receiver_calls"][-1] == "stop"
    assert finished is None and rig.names().count("ended") == 2


def test_shutdown_leaves_an_already_ended_session_untouched_and_wakes_subscribers(rig):
    sid = rig.play()
    rig.ok("stop", session=sid, send_stop=False)
    sub = cast_agent.Subscriber()
    rig.agent.subscribers.add(sub)
    rig.agent.shutdown()
    assert rig.calls(sid) == ["load"] and sub.closed


# -- end of media and Up Next ---------------------------------------------------------


def test_media_that_ends_with_no_up_next_copy_finishes_without_a_stop(rig):
    sid = rig.play(duration=5.0)
    rig.run(6)
    status = rig.status(sid)
    assert status["state"] == "ended" and status["ended_reason"] == "finished"
    assert status["position"] == 5.0 and status["receiver_calls"] == ["load"]
    assert rig.names() == ["loaded", "finished", "ended"]


def test_an_empty_up_next_means_stop_after_this_item(rig):
    sid = rig.play(duration=5.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(3))
    rig.run(6)
    assert rig.status(sid)["ended_reason"] == "up_next_empty"


def test_the_agent_advances_its_own_up_next_in_order_with_no_client(rig):
    sid = rig.play(duration=5.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(7, ("b", 4.0), ("c", 3.0)))
    rig.run(5.5)
    status = rig.status(sid)
    assert status["state"] == "playing" and status["item_id"] == "b" and status["generation"] == 2
    assert status["media"] == "/media/b.mkv" and status["duration"] == 4.0
    rig.run(4.0)
    assert rig.status(sid)["item_id"] == "c" and rig.status(sid)["generation"] == 3
    rig.run(4.0)
    assert rig.status(sid)["ended_reason"] == "up_next_empty"
    assert rig.names() == ["loaded", "finished", "advanced", "loaded", "finished", "advanced", "loaded",
                           "finished", "ended"]
    advanced = [e["data"] for e in rig.events() if e["event"] == "advanced"]
    assert [(a["item_id"], a["revision"], a["generation"]) for a in advanced] == [("b", 7, 2), ("c", 7, 3)]
    assert rig.calls(sid) == ["load", "load", "load"]


def test_a_paused_item_never_finishes_or_advances(rig):
    sid = rig.play(duration=5.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(1, ("b", 5.0)))
    rig.run(3)
    rig.ok("pause", session=sid)
    rig.run(3600)
    status = rig.status(sid)
    assert status["state"] == "paused" and status["generation"] == 1 and "item_id" not in status


def test_an_older_up_next_revision_never_replaces_a_newer_one(rig):
    sid = rig.play(duration=5.0)
    assert rig.ok("set_up_next", session=sid, up_next=_up_next(5, ("new", 5.0))) == {"revision": 5, "applied": True}
    assert rig.ok("set_up_next", session=sid, up_next=_up_next(4, ("stale", 5.0))) == {"revision": 5, "applied": False}
    # An equal revision is immutable; a different queue needs a new revision.
    assert rig.ok("set_up_next", session=sid, up_next=_up_next(5, ("same", 5.0))) == {"revision": 5, "applied": False}
    rig.run(6)
    assert rig.status(sid)["item_id"] == "new"


def test_equal_revision_cannot_restore_consumed_queue_after_reconnect(rig):
    sid = rig.play(duration=2.0)
    original = _up_next(7, ("b", 4.0), ("c", 3.0))
    receipt = rig.ok("set_up_next", session=sid, up_next=original,
                     expected_generation=1, op_id="original-queue")
    rig.run(2.5)
    assert rig.status(sid)["item_id"] == "b"
    remaining = _up_next(7, ("c", 3.0))
    assert rig.status(sid)["up_next"] == remaining
    # Even after the bounded idempotency cache evicts the original receipt,
    # neither its op-id nor a new op-id can restore the consumed prefix.
    for i in range(cast_agent.OP_CACHE):
        rig.ok("set_volume", session=sid, level=0.5, op_id=f"fill-{i}")
    assert receipt == {"revision": 7, "applied": True}
    for operation in ("original-queue", "reconnected-controller"):
        assert rig.ok("set_up_next", session=sid, up_next=original,
                      expected_generation=2, op_id=operation) == {"revision": 7, "applied": False}
    assert rig.status(sid)["up_next"] == remaining
    rig.run(4.0)
    assert rig.status(sid)["item_id"] == "c"
    rig.run(4.0)
    assert rig.status(sid)["ended_reason"] == "up_next_empty"
    assert [e["data"]["item_id"] for e in rig.events() if e["event"] == "advanced"] == ["b", "c"]


def test_only_new_queue_revision_changes_remaining_items(rig):
    sid = rig.play(duration=2.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(7, ("b", 4.0), ("c", 3.0)))
    rig.run(2.5)
    assert rig.ok("set_up_next", session=sid, expected_generation=2,
                  up_next=_up_next(8, ("d", 3.0))) == {"revision": 8, "applied": True}
    assert rig.ok("set_up_next", session=sid, expected_generation=2,
                  up_next=_up_next(7, ("c", 3.0))) == {"revision": 8, "applied": False}
    rig.run(4.0)
    assert rig.status(sid)["item_id"] == "d"


def test_an_up_next_item_with_a_bad_duration_still_plays_with_the_default(rig):
    sid = rig.play(duration=2.0)
    rig.ok("set_up_next", session=sid, up_next={"revision": 1, "items": [
        {"item_id": "odd", "media": "/m/odd.mkv", "options": {"duration": -3}}]})
    rig.run(3)
    status = rig.status(sid)
    assert status["state"] == "playing" and status["duration"] == cast_agent.FAKE_DEFAULT_DURATION


def test_a_manual_load_clears_the_item_the_agent_advanced_to(rig):
    sid = rig.play(duration=2.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(1, ("b", 50.0)))
    rig.run(3)
    assert rig.status(sid)["item_id"] == "b"
    rig.ok("load", session=sid, media="/m/manual.mkv")
    assert "item_id" not in rig.status(sid)


def test_a_session_can_be_loaded_again_after_it_finished(rig):
    sid = rig.play(duration=2.0)
    rig.run(3)
    assert rig.status(sid)["state"] == "ended"
    rig.ok("load", session=sid, media="/m/again.mkv", options={"duration": 9.0})
    status = rig.status(sid)
    assert status["state"] == "playing" and status["generation"] == 2 and "ended_reason" not in status


def test_an_ended_session_never_revives_beside_a_newer_session_on_its_receiver(rig):
    old = rig.play(duration=2.0)
    rig.run(3)
    new = rig.play()  # the receiver was free, so it was reopened
    assert rig.err("load", session=old, media="/m/again.mkv") == "busy"
    assert rig.status(old)["state"] == "ended" and rig.calls(old) == ["load"]
    assert rig.status(new)["state"] == "playing" and rig.agent.live_count() == 1


def test_an_ended_session_never_revives_past_the_session_limit(rig):
    old = rig.play("a", duration=2.0)
    rig.run(3)
    rig.play("b")
    rig.play("c")
    assert rig.err("load", session=old, media="/m/again.mkv") == "busy"
    assert rig.agent.live_count() == cast_agent.MAX_LIVE_SESSIONS


# -- drain and update handoff ---------------------------------------------------------


def test_drain_refuses_new_work_but_every_control_of_a_live_cast_still_works(rig):
    sid = rig.play(duration=600.0)
    assert rig.ok("drain", deadline=5.0) == {"draining": True, "live": 1}
    assert rig.err("open", receiver="fake:other") == "draining"
    assert rig.err("load", session=sid, media="/m/new.mkv") == "draining"
    rig.ok("pause", session=sid)
    rig.ok("resume", session=sid)
    rig.ok("seek", session=sid, position=50.0)
    rig.ok("set_volume", session=sid, level=0.3)
    rig.ok("restart_at", session=sid, position=60.0)
    rig.run(600)  # far past the advisory deadline
    assert rig.status(sid)["state"] == "ended" and "stop" not in rig.calls(sid)
    assert rig.status(sid)["ended_reason"] == "finished"


def test_drain_is_announced_once_and_carries_its_deadline(rig):
    rig.ok("drain", deadline=12.5)
    rig.ok("drain")
    rig.ok("exit_when_idle")
    drains = [e for e in rig.events() if e["event"] == "draining"]
    assert len(drains) == 1 and drains[0]["data"] == {"deadline": 12.5}


def test_self_advance_continues_while_draining(rig):
    sid = rig.play(duration=3.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(1, ("b", 3.0)))
    rig.ok("drain")
    rig.run(4)
    assert rig.status(sid)["state"] == "playing" and rig.status(sid)["item_id"] == "b"


def test_exit_when_idle_waits_for_playing_and_paused_casts(rig):
    sid = rig.play(duration=10.0)
    assert rig.ok("exit_when_idle") == {"draining": True, "live": 1}
    rig.run(5)
    assert not rig.agent.should_exit()
    rig.ok("pause", session=sid)
    rig.run(3600)
    assert not rig.agent.should_exit()  # a paused cast is still a cast
    rig.ok("resume", session=sid)
    rig.run(6)
    assert rig.status(sid)["state"] == "ended" and rig.agent.should_exit()


def test_exit_when_idle_with_nothing_playing_exits_after_its_reply_can_be_sent(rig):
    assert not rig.agent.should_exit()
    rig.ok("exit_when_idle")
    assert not rig.agent.should_exit()  # the reply must reach the caller first
    rig.clock.advance(0.25)
    assert rig.agent.should_exit()


def test_drain_alone_never_exits_the_agent(rig):
    rig.ok("drain")
    rig.clock.advance(3600)
    assert not rig.agent.should_exit()


@pytest.mark.parametrize("service, live, ready", [
    ("core", True, True), ("portal", True, True), ("mesh", True, True),
    ("cast-agent", True, False), ("cast-agent", False, True), ("core", False, True)])
def test_prepare_is_ready_for_any_other_service_but_never_for_its_own_bounce_while_live(rig, service, live, ready):
    if live:
        rig.play(duration=600.0)
    receipt = proto.parse_ready(rig.ok("prepare", handoff=_handoff(service)))
    assert receipt["ready"] is ready and receipt["handoff"] == _handoff(service)
    assert receipt["expires_at"] - receipt["sampled_at"] == cast_agent.READY_TTL_S


def test_a_paused_cast_also_blocks_the_agents_own_bounce(rig):
    sid = rig.play()
    rig.ok("pause", session=sid)
    assert rig.ok("prepare", handoff=_handoff("cast-agent"))["ready"] is False


def test_prepare_reports_the_shortest_remaining_playback_across_live_casts(rig):
    rig.play("a", duration=100.0)
    rig.play("b", duration=40.0)
    rig.run(10)
    assert rig.ok("prepare", handoff=_handoff())["buffered_s"] == 30.0
    assert Rig().ok("prepare", handoff=_handoff())["buffered_s"] == 0.0


def test_prepare_buffer_is_the_delivered_contiguous_range_not_duration_minus_position(rig):
    sid = rig.ok("open", receiver="fake:tv", cfg={})["session"]
    rig.ok("load", session=sid, media="/m.mkv", options={"duration": 600.0, "delivered": 45.0})
    rig.run(10)
    assert rig.ok("prepare", handoff=_handoff())["buffered_s"] == 35.0
    rig.run(40)  # playback outran the stalled endpoint: no fake buffer remains
    assert rig.ok("prepare", handoff=_handoff())["buffered_s"] == 0.0


def test_prepare_takes_the_least_delivered_cast_and_restart_keeps_the_delivery_edge(rig):
    sid = rig.ok("open", receiver="fake:a", cfg={})["session"]
    rig.ok("load", session=sid, media="/a.mkv", options={"duration": 600.0, "delivered": 20.0})
    rig.play("b", duration=100.0)
    assert rig.ok("prepare", handoff=_handoff())["buffered_s"] == 20.0
    rig.ok("restart_at", session=sid, position=5.0)
    assert rig.ok("prepare", handoff=_handoff())["buffered_s"] == 15.0


@pytest.mark.parametrize("bad", [-1, True, "9"])
def test_load_refuses_an_uncertain_delivered_option(rig, bad):
    sid = rig.ok("open", receiver="fake:tv", cfg={})["session"]
    assert rig.err("load", session=sid, media="/m.mkv", options={"delivered": bad}) == "bad_arguments"


def test_prepare_changes_no_playback_and_sends_nothing_to_the_receiver(rig):
    sid = rig.play()
    before = len(rig.events())
    rig.ok("prepare", handoff=_handoff())
    rig.ok("handoff_aborted", operation="op-1", reason="rollback")
    assert rig.calls(sid) == ["load"] and len(rig.events()) == before
    assert rig.status(sid)["state"] == "playing" and not rig.agent.draining


def test_handoff_done_and_aborted_report_whether_the_operation_was_known(rig):
    rig.ok("prepare", handoff=_handoff(operation="x"))
    assert rig.ok("handoff_done", operation="x")["known"] is True
    assert rig.ok("handoff_done", operation="x")["known"] is False
    assert rig.ok("handoff_aborted", operation="never")["known"] is False


def test_remembered_handoffs_are_bounded(rig):
    for n in range(cast_agent.MAX_HANDOFFS + 20):
        rig.ok("prepare", handoff=_handoff(operation=f"h{n}"))
    assert len(rig.agent.handoffs) == cast_agent.MAX_HANDOFFS
    assert rig.ok("handoff_done", operation="h0")["known"] is False  # oldest evicted


# -- idempotency ----------------------------------------------------------------------


def test_a_replayed_op_id_returns_the_first_reply_and_acts_once(rig):
    sid = rig.ok("open", receiver="fake:tv", op_id="open-1")["session"]
    assert rig.ok("open", receiver="fake:tv", op_id="open-1")["session"] == sid
    first = rig.ok("load", session=sid, media="/m/a.mkv", op_id="load-1")
    rig.run(30)
    again = rig.ok("load", session=sid, media="/m/a.mkv", op_id="load-1")
    assert again == first and rig.status(sid)["position"] == 30.0  # not reloaded
    assert rig.calls(sid) == ["load"] and len(rig.agent.sessions) == 1


def test_a_replayed_failure_stays_a_failure_even_after_the_cause_is_gone(rig):
    sid = rig.ok("open", receiver="fake:tv")["session"]
    assert rig.err("pause", session=sid, op_id="p-1") == "bad_arguments"
    rig.ok("load", session=sid, media="/m/a.mkv")
    assert rig.err("pause", session=sid, op_id="p-1") == "bad_arguments"
    assert rig.status(sid)["state"] == "playing"


def test_the_op_cache_is_bounded_and_keeps_recently_replayed_entries(rig):
    sid = rig.play()
    rig.ok("set_muted", session=sid, muted=True, op_id="keep")
    for n in range(cast_agent.OP_CACHE - 1):
        rig.ok("set_muted", session=sid, muted=bool(n % 2), op_id=f"fill-{n}")
        if n % 50 == 0:
            rig.ok("set_muted", session=sid, muted=True, op_id="keep")  # replay refreshes it
    assert len(rig.agent.ops) <= cast_agent.OP_CACHE and "keep" in rig.agent.ops


def test_read_commands_are_never_cached(rig):
    sid = rig.play()
    rig.run(5)
    first = rig.status(sid)["position"]
    rig.run(5)
    assert rig.status(sid)["position"] == first + 5.0


# -- events, ring and journal ---------------------------------------------------------


def test_sequence_numbers_only_increase_and_samples_stay_out_of_the_replay_ring(rig):
    sid = rig.play()
    rig.run(10)
    rig.ok("pause", session=sid)
    seqs = [e["seq"] for e in rig.events()]
    assert seqs == sorted(set(seqs)) and rig.names() == ["loaded", "paused"]
    assert rig.agent.seq > seqs[-1] - 1 and rig.agent.seq >= 10  # samples consumed seq numbers


def test_samples_are_sent_about_once_a_second_only_for_live_casts(rig):
    sub = cast_agent.Subscriber()
    rig.agent.subscribers.add(sub)
    seen = []
    live = rig.play("a")
    idle = rig.ok("open", receiver="fake:b")["session"]
    for _ in range(40):
        rig.run(0.25)
        seen += [m for m in sub.take(0)[0] if m["event"] == "sample"]
    assert 9 <= len(seen) <= 11
    assert {m["data"]["session"] for m in seen} == {live} and idle not in {m["data"]["session"] for m in seen}
    positions = [m["data"]["position"] for m in seen]
    assert positions == sorted(positions)


def test_events_since_returns_only_newer_events(rig):
    sid = rig.play()
    mark = rig.agent.seq
    rig.ok("pause", session=sid)
    rig.ok("resume", session=sid)
    assert rig.names(mark) == ["paused", "resumed"]
    assert rig.names(rig.agent.seq) == []


def test_a_reader_that_fell_past_the_ring_is_told_to_resync(rig):
    sid = rig.play()
    for _ in range(proto.EVENT_RING + 10):
        rig.agent.emit("paused", {"session": sid})
    page = rig.ok("events_since", seq=0)
    assert page["resync"] is True
    assert rig.ok("events_since", seq=rig.agent.seq - 3)["resync"] is False
    assert len(rig.agent.ring) == proto.EVENT_RING


def test_a_large_backlog_is_paged_and_every_page_fits_one_message(rig):
    sid = rig.play()
    for _ in range(proto.EVENT_RING - 1):
        rig.agent.emit("paused", {"session": sid})
    seen, since, pages = [], 0, 0
    while True:
        page = rig.ok("events_since", seq=since)
        assert len(proto.encode(proto.ok(page, 1))) <= proto.MAX_MESSAGE_BYTES
        seen += [e["seq"] for e in page["events"]]
        pages += 1
        if not page["more"]:
            break
        since = seen[-1]
    assert seen == [e["seq"] for e in rig.agent.ring] and pages >= 1


def test_every_event_and_reply_stays_inside_the_wire_contract(rig):
    sid = rig.play(duration=4.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(2, ("b", 4.0)))
    rig.ok("pause", session=sid)
    rig.ok("resume", session=sid)
    rig.ok("drain", deadline=3.0)
    rig.run(10)
    events = rig.events()
    assert {"loaded", "paused", "resumed", "draining", "finished", "advanced", "ended"} <= {e["event"] for e in events}
    for message in events:
        parsed = proto.parse_event(proto.decode(proto.encode(message)))
        assert parsed["event"] in proto.EVENTS
        if parsed["event"] == "ended":
            assert parsed["data"]["reason"] in proto.ENDED_REASONS
    for snapshot in rig.ok("sessions")["sessions"]:
        assert proto.parse_session(snapshot)["session"] == snapshot["session"]
    hello = proto.parse_hello_result(rig.agent.hello_result())
    assert hello["proto"] == proto.PROTO_VERSION and hello["seq"] == rig.agent.seq


def test_state_events_are_journalled_in_order_and_samples_are_not(tmp_path):
    path = tmp_path / "cast-agent.journal"
    rig = Rig(journal=cast_agent.Journal(path))
    sid = rig.play(duration=3.0)
    rig.run(4)
    lines = [proto.decode(line) for line in path.read_bytes().splitlines()]
    assert [m["event"] for m in lines] == ["loaded", "finished", "ended"]
    assert [m["seq"] for m in lines] == sorted(m["seq"] for m in lines)
    assert all(m["data"]["session"] == sid for m in lines)
    if sys.platform != "win32":                      # Windows has no POSIX permission bits
        assert (path.stat().st_mode & 0o777) == 0o600


def test_the_journal_rotates_once_and_stays_bounded(tmp_path):
    path = tmp_path / "j"
    rig = Rig(journal=cast_agent.Journal(path, max_bytes=1500))
    sid = rig.play()
    for _ in range(400):
        rig.agent.emit("paused", {"session": sid})
    assert path.stat().st_size <= 1500 and path.with_name("j.1").stat().st_size <= 1500
    assert sorted(p.name for p in tmp_path.iterdir()) == ["j", "j.1"]


def test_a_journal_that_cannot_be_written_never_stops_playback(tmp_path):
    journal = cast_agent.Journal(tmp_path / "missing-dir" / "j")
    rig = Rig(journal=journal)
    sid = rig.play(duration=3.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(1, ("b", 3.0)))
    rig.run(4)
    assert rig.status(sid)["state"] == "playing" and rig.status(sid)["item_id"] == "b"
    assert journal.errors >= 3


# -- subscribers ----------------------------------------------------------------------


def test_a_subscriber_gets_state_events_in_order_and_only_the_latest_sample_per_session():
    sub = cast_agent.Subscriber()
    sub.push(proto.event("loaded", 1, {"session": "a", "generation": 1, "stream_url": "u"}))
    for seq in range(2, 30):
        sub.push(proto.event("sample", seq, {"session": "a", "position": float(seq)}))
        sub.push(proto.event("sample", seq + 100, {"session": "b", "position": float(seq)}))
    sub.push(proto.event("paused", 200, {"session": "a"}))
    batch, overflow = sub.take(0)
    assert not overflow
    assert [m["event"] for m in batch] == ["loaded", "paused", "sample", "sample"]
    assert {m["data"]["session"]: m["data"]["position"] for m in batch if m["event"] == "sample"} == {"a": 29.0, "b": 29.0}
    assert sub.take(0) == ([], False)


def test_a_slow_subscriber_overflows_to_resync_instead_of_growing_without_bound():
    sub = cast_agent.Subscriber()
    for seq in range(proto.EVENT_RING * 3):
        sub.push(proto.event("paused", seq + 1, {"session": "a"}))
        assert len(sub.events) <= proto.EVENT_RING
    _batch, overflow = sub.take(0)
    assert overflow and sub.take(0)[1] is False  # reported once


def test_a_slow_subscriber_never_blocks_or_loses_playback_for_others(rig):
    slow, fast = cast_agent.Subscriber(), cast_agent.Subscriber()
    rig.agent.subscribers |= {slow, fast}
    sid = rig.play(duration=2.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(1, *[(f"i{n}", 2.0) for n in range(60)]))
    got = []
    for _ in range(60 * 10):
        rig.run(0.25)
        got += [m["event"] for m in fast.take(0)[0]]
    assert got.count("advanced") == 60 and slow.overflow is False  # 60 * 3 events fits the ring
    assert rig.status(sid)["ended_reason"] == "up_next_empty"


# -- process entry --------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "0", "true", "yes", "2"])
def test_main_refuses_to_serve_unless_the_flag_is_exactly_one(monkeypatch, capsys, tmp_path, value):
    if value is None:
        monkeypatch.delenv(cast_agent.FLAG_ENV, raising=False)
    else:
        monkeypatch.setenv(cast_agent.FLAG_ENV, value)
    code = cast_agent.main(["--socket", str(tmp_path / "a.sock"), "--state-dir", str(tmp_path / "state")])
    assert code == cast_agent.EXIT_FLAG_OFF
    assert "disabled" in capsys.readouterr().err
    assert not (tmp_path / "state").exists() and not (tmp_path / "a.sock").exists()  # nothing created


def test_nothing_in_the_product_launches_or_imports_the_agent_yet():
    """No automatic daemon launch; only the isolated manager entry is admitted."""
    root = Path(__file__).resolve().parents[1]
    users = []
    for path in [*(root / "src").glob("*.py"), *(root / "setup").glob("*.py"), root / "sc.py"]:
        if path.name in ("cast_agent.py", "cast_agent_protocol.py"):
            continue
        text = path.read_text(encoding="utf-8")
        if "import cast_agent\n" in text or "from cast_agent import" in text or '"cast_agent"' in text \
                or "-m cast_agent" in text or cast_agent.FLAG_ENV in text:
            users.append(path.name)
    assert users == ["cast_agent_service.py"]


def test_limits_match_the_design_document():
    doc = (Path(__file__).resolve().parents[1] / "docs" / "CAST_AGENT.md").read_text(encoding="utf-8")
    assert "max 8 clients" in doc and cast_agent.MAX_CLIENTS == 8
    assert "ring of 512" in doc and proto.EVENT_RING == 512
    assert cast_agent.SOCKET_NAME == "agent.sock" and "`agent.sock`" in doc
    assert cast_agent.REPLY_BUDGET < proto.MAX_MESSAGE_BYTES


# -- randomised state machine ---------------------------------------------------------


@pytest.mark.parametrize("seed", range(25))
def test_random_command_storms_keep_every_invariant(seed):
    """Whatever a client sends, in any order: no crash, no stray STOP, bounded state."""
    rng = random.Random(seed)
    rig = Rig()
    stops_allowed: dict[str, int] = {}
    last_seq = 0
    generations: dict[str, int] = {}
    receivers = ["a", "b", "c"]
    for step in range(400):
        sids = list(rig.agent.sessions) or ["none"]
        sid = rng.choice(sids)
        choice = rng.randrange(16)
        if choice == 0:
            rig.call("open", receiver=f"fake:{rng.choice(receivers)}", cfg={"rate": rng.choice([0.5, 1.0, 8.0])})
        elif choice == 1:
            rig.call("load", session=sid, media="/m/x.mkv", start=rng.uniform(-5, 50),
                     options={"duration": rng.choice([1.0, 5.0, 60.0])})
        elif choice == 2:
            rig.call("pause", session=sid)
        elif choice == 3:
            rig.call("resume", session=sid)
        elif choice == 4:
            rig.call("seek", session=sid, position=rng.uniform(-10, 100))
        elif choice == 5:
            rig.call("restart_at", session=sid, position=rng.uniform(0, 30))
        elif choice == 6:
            send = rng.random() < 0.5
            session = rig.agent.sessions.get(sid)
            if send and session is not None and session.state != "ended":
                stops_allowed[sid] = stops_allowed.get(sid, 0) + 1
            rig.call("stop", session=sid, send_stop=send)
        elif choice == 7:
            rig.call("close", session=sid)
        elif choice == 8:
            rig.call("set_up_next", session=sid, up_next=_up_next(
                rng.randrange(20), *[(f"i{step}-{n}", rng.choice([1.0, 3.0])) for n in range(rng.randrange(4))]))
        elif choice == 9:
            rig.call("set_volume", session=sid, level=rng.uniform(-1, 2))
        elif choice == 10:
            rig.call("prepare", handoff=_handoff(rng.choice(["core", "cast-agent"]), f"h{rng.randrange(40)}"))
        elif choice == 11:
            rig.call("handoff_done", operation=f"h{rng.randrange(40)}")
        elif choice == 12 and rng.random() < 0.05:
            rig.call("drain")
        else:
            rig.run(rng.choice([0.25, 1.0, 4.0]))
        agent = rig.agent
        assert agent.seq >= last_seq
        last_seq = agent.seq
        open_now = [s for s in agent.sessions.values() if s.state != "ended"]
        assert len(open_now) <= cast_agent.MAX_LIVE_SESSIONS
        assert len(agent.sessions) <= cast_agent.MAX_LIVE_SESSIONS + cast_agent.MAX_ENDED_SESSIONS + 1
        assert len({s.receiver for s in open_now}) == len(open_now)  # one session per receiver
        assert len(agent.ops) <= cast_agent.OP_CACHE and len(agent.handoffs) <= cast_agent.MAX_HANDOFFS
        assert len(agent.ring) <= proto.EVENT_RING
        for session in agent.sessions.values():
            assert session.generation >= generations.get(session.id, 0)
            generations[session.id] = session.generation
            assert 0.0 <= session.fake.position(rig.clock()) <= session.fake.duration
            assert list(session.fake.calls).count("stop") <= stops_allowed.get(session.id, 0)
            assert (session.state == "ended") == (session.ended_reason is not None)
            if session.ended_reason is not None:
                assert session.ended_reason in proto.ENDED_REASONS
            proto.parse_session(agent.snapshot(session))
    seqs = [e["seq"] for e in rig.agent.ring]
    assert seqs == sorted(set(seqs))
    for message in rig.agent.ring:
        proto.parse_event(proto.decode(proto.encode(message)))


def test_the_journal_appends_where_os_has_no_o_cloexec(tmp_path, monkeypatch):
    """Windows' os module has no O_CLOEXEC (and needs O_BINARY): the flag is optional, not required."""
    monkeypatch.delattr(cast_agent.os, "O_CLOEXEC", raising=False)
    path = tmp_path / "j"
    journal = cast_agent.Journal(path)
    journal.append(b"one\n")
    journal.append(b"two\n")
    assert path.read_bytes() == b"one\ntwo\n" and journal.errors == 0


def test_journal_completes_short_writes_without_tearing_the_record(tmp_path, monkeypatch):
    # #5666: a write that returns a short count must be continued until the whole record lands.
    path = tmp_path / "j"
    real = os.write
    monkeypatch.setattr(cast_agent.os, "write", lambda fd, data: real(fd, bytes(data)[:3]))
    journal = cast_agent.Journal(path)
    journal.append(b'{"a":1}\n')
    journal.append(b'{"b":2}\n')
    assert path.read_bytes() == b'{"a":1}\n{"b":2}\n' and journal.errors == 0


def test_journal_full_disk_mid_record_leaves_no_partial_line(tmp_path, monkeypatch):
    # Fault injection: the disk fills after a partial write. The torn bytes are removed so the
    # next record is not glued onto them; the failure is counted and playback is not stopped.
    path = tmp_path / "j"
    journal = cast_agent.Journal(path)
    journal.append(b'{"a":1}\n')
    real, calls = os.write, []

    def flaky(fd, data):
        calls.append(1)
        if len(calls) == 1:
            return real(fd, bytes(data)[:4])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cast_agent.os, "write", flaky)
    journal.append(b'{"b":2}\n')
    assert journal.errors == 1
    monkeypatch.setattr(cast_agent.os, "write", real)
    journal.append(b'{"c":3}\n')
    assert path.read_bytes() == b'{"a":1}\n{"c":3}\n'


@pytest.mark.parametrize("case", ["valid", "empty", "bad-peer", "bad-version", "regressed-sequence",
                                  "duplicate-session", "duplicate-receiver", "unknown-state",
                                  "missing-url", "zero-generation", "oversized", "missing-list"])
def test_cast_agent_observation_fails_closed_on_ambiguous_state(rig, case):
    from cast_agent_client import AgentUnavailable, _observation

    sid = rig.play()
    hello = rig.agent.hello_result()
    result = rig.ok("sessions")
    peer_pid = hello["agent_pid"]
    row = result["sessions"][0]
    if case == "empty":
        result["sessions"] = []
    elif case == "bad-peer":
        peer_pid += 1
    elif case == "bad-version":
        hello["proto"] += 1
    elif case == "regressed-sequence":
        result["seq"] = hello["seq"] - 1
    elif case == "duplicate-session":
        result["sessions"].append(dict(row))
    elif case == "duplicate-receiver":
        result["sessions"].append({**row, "session": "another"})
    elif case == "unknown-state":
        row["state"] = "unknown"
    elif case == "missing-url":
        row.pop("stream_url")
    elif case == "zero-generation":
        row["generation"] = 0
    elif case == "oversized":
        result["sessions"] *= 5
    elif case == "missing-list":
        result.pop("sessions")
    if case in ("valid", "empty"):
        observed = _observation(hello, result, peer_pid)
        assert [s["session"] for s in observed["sessions"]] == ([sid] if case == "valid" else [])
    else:
        with pytest.raises((AgentUnavailable, proto.ProtocolError)):
            _observation(hello, result, peer_pid)
    assert rig.calls(sid) == ["load"]


def test_conflicting_operation_id_never_replays_success_or_mutates_receiver(rig):
    sid = rig.ok("open", receiver="fake:tv")["session"]
    first = rig.ok("load", session=sid, media="/media/a.mkv", op_id="load-bound")
    assert rig.err("load", session=sid, media="/media/b.mkv", op_id="load-bound") == "bad_arguments"
    assert rig.err("stop", session=sid, send_stop=True, op_id="load-bound") == "bad_arguments"
    assert rig.status(sid)["state"] == "playing"
    assert rig.calls(sid) == ["load"]
    assert rig.ok("load", session=sid, media="/media/a.mkv", op_id="load-bound") == first


def test_prepare_replay_cannot_authorise_a_different_candidate_or_worker(rig):
    sid = rig.play()
    handoff = _handoff()
    first = rig.ok("prepare", handoff=handoff, op_id="prepare-bound")
    for field, value in (("candidate_sha", "b" * 40), ("operation", "new-op"),
                         ("media_epoch", "new-epoch"), ("worker_instance", "new-worker"),
                         ("service", "cast-agent")):
        assert rig.err("prepare", handoff={**handoff, field: value},
                       op_id="prepare-bound") == "bad_arguments"
    assert list(rig.agent.handoffs) == [handoff["operation"]]
    assert rig.ok("prepare", handoff=dict(reversed(list(handoff.items()))),
                  op_id="prepare-bound") == first
    assert rig.calls(sid) == ["load"]


def test_operation_receipt_is_detached_from_subsequent_session_and_caller_changes(rig):
    sid = rig.play(duration=2.0)
    rig.ok("set_up_next", session=sid, up_next=_up_next(1, ("next", 60.0)))
    first = rig.ok("pause", session=sid, op_id="pause-bound")
    first["up_next"]["items"][0]["title"] = "mutated by caller"
    assert rig.status(sid)["up_next"] == _up_next(1, ("next", 60.0))
    rig.ok("resume", session=sid)
    rig.run(3)
    replay = rig.ok("pause", session=sid, op_id="pause-bound")
    assert replay["state"] == "paused"
    assert replay["up_next"] == _up_next(1, ("next", 60.0))
    assert rig.status(sid)["state"] == "playing"
    assert rig.calls(sid) == ["load", "pause", "resume", "load"]

@pytest.mark.parametrize("command,extra", [
    ("load", {"media": "/media/stale.mkv"}),
    ("pause", {}), ("resume", {}), ("seek", {"position": 45.0}),
    ("set_volume", {"level": 0.3}), ("set_muted", {"muted": True}),
    ("restart_at", {"position": 10.0}), ("stop", {"send_stop": True}),
    ("close", {}), ("set_up_next", {"up_next": {"revision": 1, "items": []}}),
])
def test_generation_fence_rejects_all_stale_session_mutations(rig, command, extra):
    sid = rig.play()
    rig.ok("load", session=sid, media="/media/new.mkv", expected_generation=1)
    before = rig.status(sid)
    assert before["generation"] == 2
    assert rig.err(command, session=sid, expected_generation=1, **extra) == "bad_arguments"
    assert rig.status(sid) == before
    assert rig.calls(sid) == ["load", "load"]


def test_generation_fence_survives_autonomous_advance_and_exact_replay(rig):
    sid = rig.play(duration=2.0)
    rig.ok("set_up_next", session=sid, expected_generation=1,
           up_next=_up_next(1, ("next", 60.0)))
    rig.run(3)
    assert rig.status(sid)["generation"] == 2
    assert rig.err("stop", session=sid, send_stop=True, expected_generation=1) == "bad_arguments"
    paused = rig.ok("pause", session=sid, expected_generation=2, op_id="pause-current")
    rig.ok("load", session=sid, media="/media/new.mkv", expected_generation=2)
    assert rig.ok("pause", session=sid, expected_generation=2, op_id="pause-current") == paused
    assert rig.status(sid)["state"] == "playing"
    assert rig.status(sid)["generation"] == 3
    assert rig.calls(sid) == ["load", "load", "pause", "load"]

@pytest.mark.parametrize("stale", [False, True])
def test_subscription_ack_and_backlog_leave_owner_free_and_preserve_live_boundary(rig, monkeypatch, stale):
    from types import SimpleNamespace
    from unittest.mock import Mock

    sid = rig.play()
    if stale:
        for _ in range(proto.EVENT_RING + 1):
            rig.agent.emit("paused", {"session": sid})
    seq = rig.agent.seq
    expected = [] if stale else rig.events()
    sent = []
    conn = Mock()
    conn.recv.return_value = b""
    stop = Mock()
    stop.is_set.return_value = False
    monkeypatch.setattr(cast_agent.select, "select", lambda *_: ([conn], [], []))

    def send(sock, message):
        assert sock is conn and not rig.agent.lock._is_owned()
        sent.append(message)
        if len(sent) == 1:
            assert message == proto.ok({"seq": seq}, 9)
            # Model playback progressing while the socket is slow. The live
            # event must be queued after the captured backlog, never lost.
            rig.ok("pause", session=sid)

    server = SimpleNamespace(agent=rig.agent, _stop=stop, _send=send)
    cast_agent.AgentServer._subscribe(server, conn, 0, 9)
    prefix = [proto.event("resync", seq)] if stale else expected
    assert sent[1:-1] == prefix
    assert sent[-1] == proto.event("paused", seq + 1, {"session": sid})
    assert rig.status(sid)["state"] == "paused"
    assert rig.calls(sid) == ["load", "pause"]
    assert not rig.agent.subscribers


def _signal_again_at_every_line(handler) -> bool:
    """Run *handler* as a signal would, delivering it again before every line; False if stuck."""
    def again(frame, event, arg):
        if event == "line":
            handler()  # CPython does not trace calls made by a trace function
        return again

    def first() -> None:
        sys.settrace(again)
        try:
            handler()
        finally:
            sys.settrace(None)

    thread = threading.Thread(target=first, daemon=True)  # a deadlock must not hang the run
    thread.start()
    thread.join(5)
    return not thread.is_alive()


@pytest.mark.skipif(os.name == "nt", reason="Unix socket, as test_cast_agent.py")
def test_a_stop_signal_arriving_inside_the_agent_stop_handler_cannot_deadlock(monkeypatch):
    """A second signal during the first handler used to block the main thread for good (#9148)."""
    handlers, results = [], []
    monkeypatch.setenv(cast_agent.FLAG_ENV, "1")
    monkeypatch.setattr(cast_agent.signal, "signal", lambda n, h: handlers.append(h))

    def stop_twice(_agent):
        results.append(_signal_again_at_every_line(lambda: handlers[0](2, None)))
        assert results[-1]  # raise here: the loop's own wait would hang on a held lock
        return False  # leave by the stop flag

    monkeypatch.setattr(cast_agent.Agent, "should_exit", stop_twice)
    root = Path(tempfile.mkdtemp(prefix="sca-", dir="/tmp"))  # short AF_UNIX path
    try:
        assert cast_agent.main(["--socket", str(root / "a.sock"), "--state-dir", str(root)]) == 0
    finally:
        shutil.rmtree(root, ignore_errors=True)
    assert results == [True]
