"""Transition-table, validation and fencing coverage for chrome_ingress_session (#3098)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chrome_ingress_session import (KINDS, MAX_REVISION, Event, Phase, SourceKind, Transition, advance)

SID = "0123456789abcdef" * 2


def ev(kind, seq=1, epoch=0, source=SourceKind.SEEKABLE, session=SID, rid="req-1"):
    return Event(session, epoch, seq, kind, source, rid)


def step(phase, event, last=0, epoch=0, session=SID):
    return advance(phase, event, current_session=session, current_epoch=epoch, last_sequence=last)


HAPPY = [(Phase.IDLE, "auth_begin", Phase.AUTH), (Phase.AUTH, "auth_ok", Phase.NEGOTIATING),
         (Phase.NEGOTIATING, "negotiate", Phase.WAITING), (Phase.WAITING, "select_output", Phase.BUFFERING),
         (Phase.BUFFERING, "buffer_ready", Phase.BUFFERING), (Phase.BUFFERING, "receiver_playing", Phase.PLAYING),
         (Phase.PLAYING, "pause", Phase.PAUSED), (Phase.PAUSED, "resume", Phase.BUFFERING),
         (Phase.PAUSED, "receiver_playing", Phase.PLAYING), (Phase.STOPPING, "stopped", Phase.ENDED)]


@pytest.mark.parametrize("phase,kind,expected", HAPPY)
def test_every_legal_edge_is_accepted(phase, kind, expected):
    assert step(phase, ev(kind)) == Transition(expected, True, None)


def test_every_other_edge_is_illegal_and_keeps_phase():
    legal = {(p, k) for p, k, _ in HAPPY}
    for phase in Phase:
        if phase in (Phase.ENDED, Phase.FAILED):
            continue
        for kind in KINDS - {"fail", "stop"}:
            if (phase, kind) not in legal:
                assert step(phase, ev(kind)) == Transition(phase, False, "illegal_transition"), (phase, kind)


def test_buffering_cannot_skip_to_playing_from_earlier_phases():
    for phase in (Phase.IDLE, Phase.AUTH, Phase.NEGOTIATING, Phase.WAITING):
        assert step(phase, ev("receiver_playing")).accepted is False


@pytest.mark.parametrize("phase", [p for p in Phase if p not in (Phase.ENDED, Phase.FAILED)])
def test_fail_always_wins_and_stop_enters_stopping(phase):
    assert step(phase, ev("fail")) == Transition(Phase.FAILED, True)
    expected = Transition(Phase.STOPPING, True) if phase is not Phase.STOPPING else \
        Transition(Phase.STOPPING, False, "illegal_transition")
    assert step(phase, ev("stop")) == expected


@pytest.mark.parametrize("phase", [Phase.ENDED, Phase.FAILED])
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_terminal_phases_accept_nothing(phase, kind):
    assert step(phase, ev(kind)) == Transition(phase, False, "terminal")


def test_fence_order_session_then_epoch_then_sequence():
    other = "f" * 32
    assert step(Phase.IDLE, ev("auth_begin", session=other)).code == "session_mismatch"
    assert step(Phase.IDLE, ev("auth_begin", epoch=1)).code == "stale_epoch"
    assert step(Phase.IDLE, ev("auth_begin", seq=5), last=5).code == "stale_sequence"
    assert step(Phase.IDLE, ev("auth_begin", seq=4), last=5).code == "stale_sequence"
    assert step(Phase.IDLE, ev("auth_begin", seq=0), last=-1).accepted is True
    # fences beat terminal and kind rules
    assert step(Phase.ENDED, ev("fail", epoch=9)).code == "stale_epoch"


@pytest.mark.parametrize("kind", ["select_output", "buffer_ready", "receiver_playing", "pause", "resume"])
def test_unsupported_source_cannot_present_playback(kind):
    unsupported = ev(kind, source=SourceKind.UNSUPPORTED)
    phase = {"select_output": Phase.WAITING, "buffer_ready": Phase.BUFFERING,
             "receiver_playing": Phase.BUFFERING, "pause": Phase.PLAYING, "resume": Phase.PAUSED}[kind]
    assert step(phase, unsupported) == Transition(phase, False, "unsupported_source")


def test_unsupported_source_may_still_authenticate_fail_and_stop():
    u = SourceKind.UNSUPPORTED
    assert step(Phase.IDLE, ev("auth_begin", source=u)).accepted
    assert step(Phase.WAITING, ev("fail", source=u)).phase is Phase.FAILED
    assert step(Phase.WAITING, ev("stop", source=u)).phase is Phase.STOPPING


@pytest.mark.parametrize("bad", [
    ev("auth_begin", session="short"), ev("auth_begin", session="G" * 32), ev("auth_begin", session=SID.upper()),
    ev("auth_begin", session=SID + "\n"), ev("nope"), ev("auth_begin", rid=""), ev("auth_begin", rid="x" * 129),
    ev("auth_begin", rid="bad id"), ev("auth_begin", rid="line\n"), ev("auth_begin", seq=-1),
    ev("auth_begin", seq=MAX_REVISION + 1), ev("auth_begin", seq=True), ev("auth_begin", epoch=-1),
    ev("auth_begin", epoch=1.0), Event(SID, 0, 1, "auth_begin", "seekable_media", "r"),
    Event(5, 0, 1, "auth_begin", SourceKind.LIVE, "r"), Event(SID, 0, 1, 7, SourceKind.LIVE, "r"),
    Event(SID, 0, 1, "auth_begin", SourceKind.LIVE, None), "not an event", None])
def test_malformed_events_are_rejected_uniformly(bad):
    assert step(Phase.IDLE, bad) == Transition(Phase.IDLE, False, "invalid_event")


@pytest.mark.parametrize("session,epoch,last", [
    (None, 0, 0), ("short", 0, 0), (SID, -1, 0), (SID, True, 0), (SID, MAX_REVISION + 1, 0),
    (SID, 0, -2), (SID, 0, MAX_REVISION + 1), (SID, 0, 1.5)])
def test_malformed_controller_state_is_rejected(session, epoch, last):
    out = advance(Phase.IDLE, ev("auth_begin"), current_session=session, current_epoch=epoch, last_sequence=last)
    assert out == Transition(Phase.IDLE, False, "invalid_event")


def test_boundary_revisions_accepted():
    big = ev("auth_begin", seq=MAX_REVISION, epoch=MAX_REVISION)
    assert step(Phase.IDLE, big, last=MAX_REVISION - 1, epoch=MAX_REVISION).accepted


def test_unknown_phase_raises():
    with pytest.raises(ValueError):
        step("idle", ev("auth_begin"))
    with pytest.raises(ValueError):
        step(None, ev("auth_begin"))


def test_full_session_walk_with_monotonic_sequence():
    phase, seq = Phase.IDLE, 0
    for kind in ("auth_begin", "auth_ok", "negotiate", "select_output", "buffer_ready", "receiver_playing",
                 "pause", "resume", "receiver_playing", "stop", "stopped"):
        seq += 1
        out = step(phase, ev(kind, seq=seq), last=seq - 1)
        assert out.accepted, (kind, out)
        phase = out.phase
    assert phase is Phase.ENDED
    assert step(phase, ev("auth_begin", seq=seq + 1), last=seq).code == "terminal"


def test_live_mirror_follows_the_same_table():
    assert step(Phase.WAITING, ev("select_output", source=SourceKind.LIVE)).phase is Phase.BUFFERING


def test_event_and_transition_are_immutable():
    with pytest.raises(AttributeError):
        ev("auth_begin").kind = "x"
    with pytest.raises(AttributeError):
        Transition(Phase.IDLE, True).accepted = False
