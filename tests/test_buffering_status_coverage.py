"""Phase projection and toast limiting edge cases (#338)."""
from __future__ import annotations

import math

import pytest

import buffering_status as bs


def proj(now=100.0, **facts):
    return bs.project(facts, now)


def test_fresh_receiver_state_mapping_is_case_insensitive():
    for raw, phase in [("PLAYING", "playing"), ("paused", "paused"), ("Buffering", "buffering"),
                       ("IDLE", "stopped"), ("stopped", "stopped"), ("weird", "unknown")]:
        assert proj(receiver_state=raw, receiver_seen_at=99)["phase"] == phase


@pytest.mark.parametrize("seen, fresh", [(90.0, True), (89.9, False), (100.0, True), (100.1, False)])
def test_freshness_boundaries_including_clock_skew(seen, fresh):
    out = proj(receiver_state="PLAYING", receiver_seen_at=seen)
    assert (out["phase"] == "playing") is fresh
    assert (out["at"] == seen) if fresh else out["at"] is None


def test_stale_with_prior_session_is_offline_without_is_unknown():
    stale = dict(receiver_state="PLAYING", receiver_seen_at=0)
    assert proj(**stale, had_session=True)["phase"] == "offline"
    assert proj(**stale)["phase"] == "unknown"
    assert proj(offline=True)["phase"] == "offline"
    assert proj()["phase"] == "unknown"


def test_phase_precedence_recovering_then_stage_then_offline():
    base = dict(receiver_state="PLAYING", receiver_seen_at=99, offline=True, stage="starting")
    assert proj(**base, recovering=True)["phase"] == "recovering"
    assert proj(**base)["phase"] == "starting"
    assert proj(stage="bogus", offline=True)["phase"] == "offline"
    for stage in ("preflighting", "waiting_first_frame"):
        out = proj(stage=stage)
        assert out["phase"] == stage and out["message"] == bs.MESSAGES[stage]


def test_blocked_actions_and_queue_advance():
    for phase_facts in (dict(recovering=True), dict(stage="starting"),
                        dict(receiver_state="BUFFERING", receiver_seen_at=99)):
        assert proj(**phase_facts)["blocked"] == sorted(bs.HAZARDOUS)
    assert proj(receiver_state="PLAYING", receiver_seen_at=99)["blocked"] == []
    ended = dict(receiver_state="IDLE", receiver_seen_at=99)
    assert proj(**ended, ended_normally=True)["advance_queue"] is True
    assert proj(**ended)["advance_queue"] is False
    assert proj(offline=True, ended_normally=True)["advance_queue"] is False


@pytest.mark.parametrize("value, expected", [
    (3.14159, 3.1), (0, 0.0), (-1, None), (math.nan, None), (math.inf, None),
    ("4", None), (True, None), (None, None), (10 ** 400, None),
])
def test_buffer_ahead_only_finite_non_negative_numbers(value, expected):
    out = proj(receiver_state="BUFFERING", receiver_seen_at=99, buffer_ahead_s=value)
    assert out["buffer_ahead_s"] == expected


def test_buffer_ahead_hidden_outside_buffering_or_playing_and_when_stale():
    paused = proj(receiver_state="PAUSED", receiver_seen_at=99, buffer_ahead_s=5)
    assert paused["buffer_ahead_s"] is None
    stale = proj(receiver_state="PLAYING", receiver_seen_at=0, buffer_ahead_s=5)
    assert stale["buffer_ahead_s"] is None


@pytest.mark.parametrize("seen", ["99", None, True, math.nan, math.inf])
def test_unusable_seen_at_is_never_fresh(seen):
    out = proj(receiver_state="PLAYING", receiver_seen_at=seen)
    assert out["phase"] == "unknown" and out["at"] is None


def test_error_code_only_from_catalogue():
    import errors
    known = next(iter(errors.CATALOGUE))
    assert proj(error_code=known)["code"] == known
    for bad in ("not.a.code", 5, None, ["x"]):
        assert proj(error_code=bad)["code"] == ""


def test_notifier_limit_reset_and_phase_filter():
    n = bs.Notifier(limit=2)
    assert [n.should_toast("buffering") for _ in range(3)] == [True, True, False]
    assert n.should_toast("paused") is False and n.should_toast("stopped") is False
    assert n.should_toast("playing") is False and n.sent == 0
    assert n.should_toast("offline") is True
    assert bs.Notifier(limit=0).should_toast("recovering") is False
