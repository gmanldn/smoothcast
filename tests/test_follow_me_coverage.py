"""State-machine edge coverage for room handoff and the mover (#372)."""
from __future__ import annotations

import pytest

import follow_me as fm

SNAP = {"media": "m", "rate": 2.0}


def handoff(**kw):
    return fm.Handoff("h", "src", "dst", SNAP, 0, **kw)


def test_default_names_fall_back_to_ids_and_snapshot_without_queue():
    h = handoff()
    assert h.names == ("src", "dst")
    assert h.next_action(0)["queue"] == []
    h.prepared(0, 1)
    assert h.next_action(1) is None  # nothing to do while waiting


def test_prepared_clamps_negative_position_and_started_only_from_starting():
    h = handoff()
    assert h.prepared(5, -12)["position"] == 0.0
    h.started(6)
    assert h.state == fm.CONFIRMING and h.t0 == 6
    h.started(100)  # ignored outside STARTING
    assert h.t0 == 6


def test_target_status_ignored_before_confirming():
    h = handoff()
    assert h.target_status(True, 0, 1) is None
    h.prepared(0, 0)
    assert h.target_status(True, 0, 1) is None  # still STARTING


def test_expected_position_uses_rate_and_never_runs_backwards():
    h = handoff()
    assert h.expected_position(3) == 0.0  # no start wall yet
    h.prepared(10, 100)
    assert h.expected_position(14) == pytest.approx(108.0)  # rate 2x
    assert h.expected_position(5) == 100.0                  # clock went back


def test_position_tolerance_boundary_is_inclusive():
    limit = fm.MAX_DELTA_S + 3.0
    h = handoff()
    h.prepared(0, 0)
    h.started(0)
    assert h.target_status(True, limit + 0.01, 0) is None
    assert h.target_status(True, limit, 0) == {"do": "stop_source", "source": "src"}
    assert h.finished


def test_confirm_timeout_boundary():
    h = handoff()
    h.prepared(0, 0)
    h.started(0)
    assert h.target_status(False, 0, fm.CONFIRM_TIMEOUT_S) is None  # not strictly greater
    out = h.target_status(False, 0, fm.CONFIRM_TIMEOUT_S + 0.1)
    assert out["do"] == "abort_target" and out["keep_source"] is True
    assert h.state == fm.ROLLED_BACK


def test_tick_times_out_starting_but_not_preparing_or_finished():
    h = handoff()
    assert h.tick(10 ** 6) is None  # PREPARING never ticks out
    h.prepared(0, 0)
    assert h.tick(fm.CONFIRM_TIMEOUT_S * 2) is None
    out = h.tick(fm.CONFIRM_TIMEOUT_S * 2 + 0.1)
    assert out["do"] == "abort_target" and "src" in out["message"] and "dst" in out["message"]
    assert h.tick(10 ** 6) is None


def test_fail_after_done_is_noop_and_audit_not_extended():
    h = handoff()
    h.prepared(0, 0)
    h.started(0)
    h.target_status(True, 0, 0)
    audit = list(h.actions)
    assert h.fail("late") == {"do": "none"}
    assert h.actions == audit and h.state == fm.DONE


@pytest.mark.parametrize("state, playing, expect", [
    (fm.PREPARING, True, None), (fm.STARTING, True, None),
    (fm.CONFIRMING, False, None), (fm.CONFIRMING, True, "Moved to dst."),
    (fm.DONE, True, None), (fm.ROLLED_BACK, True, None),
])
def test_source_lost(state, playing, expect):
    h = handoff()
    h.state = state
    out = h.source_lost(playing)
    assert (out["message"] if out else None) == expect
    if expect:
        assert out["do"] == "none" and h.state == fm.DONE


def test_mover_rejects_same_room_and_overlaps_but_allows_after_finish():
    m = fm.Mover()
    assert m.begin("a", "x", "x", SNAP, 0) == (None, "Already playing there.")
    h, err = m.begin("a", "x", "y", SNAP, 0, source_name="X")
    assert h and err == "" and h.names == ("X", "y")
    assert m.begin("a", "q", "r", SNAP, 0) == (h, "duplicate")
    assert m.begin("b", "x", "z", SNAP, 0)[1] == "A move is already in progress."  # same source
    assert m.begin("b", "z", "y", SNAP, 0)[1] == "A move is already in progress."  # same target
    h.state = fm.DONE
    assert m.begin("b", "x", "y", SNAP, 0)[0] is not None


def test_reap_keeps_newest_finished_and_all_active():
    m = fm.Mover()
    for i in range(5):
        h, _ = m.begin(f"h{i}", f"s{i}", f"t{i}", SNAP, 0)
        h.state = fm.DONE
    live, _ = m.begin("live", "sa", "ta", SNAP, 0)
    m.reap(keep=2)
    assert set(m.active) == {"h3", "h4", "live"}
    m.reap(keep=0)  # keep=0 reaps nothing (falsy guard)
    assert set(m.active) == {"h3", "h4", "live"}
    assert live in m.active.values()


@pytest.mark.parametrize("token_ok, role, expected", [
    (True, "host", True), (True, "cohost", True), (True, "guest", False),
    (True, "", False), (False, "host", False), (None, "host", False), (1, "cohost", True),
])
def test_authorised(token_ok, role, expected):
    assert fm.authorised(token_ok, role) is expected


@pytest.mark.parametrize("rate", [0.5, 2.0])
def test_source_is_kept_until_the_target_is_confirmed_at_any_rate(rate):
    h = fm.Handoff("h", "tv-a", "tv-b", {"media": "m", "rate": rate}, 0.0)
    h.prepared(1.0, 1800.0)
    h.started(1.0)
    assert h.target_status(False, 0.0, 2.0) is None
    assert h.target_status(True, 0.0, 3.0) is None  # playing from zero is not confirmation
    assert "stop_source" not in h.actions
    assert h.target_status(True, 1800.0 + 3.0 * rate, 4.0)["do"] == "stop_source"
