"""Edge coverage for sync_session (#373): command dedupe window, clamps, clock, drift hysteresis."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import sync_session as ss


def test_position_is_clamped_to_duration_and_rate_applies():
    s = ss.Session("m", 100, now=0)
    assert s.position(50) == 0.0                           # paused: time does not advance
    assert s.command("c", "1", 0, "play", 0) == (True, "")
    s.rate = 2.0
    assert s.position(10) == 20.0 and s.position(1000) == 100.0
    s.rate = -1.0
    assert s.position(10) == 0.0                           # never negative
    assert s.state(10)["at_server_ms"] == 10_000 and s.join(10) == s.state(10)


def test_command_rejections_leave_state_untouched():
    s = ss.Session("m", 60, 0)
    assert s.command("c", "1", 0, "dance", 0) == (False, "unknown")
    assert s.command("c", "1", 0, "play", 0)[0] is True    # an unknown action is not remembered as seen
    assert s.command("c", "1", 1, "pause", 1) == (False, "duplicate")
    assert s.command("c", "2", 0, "pause", 1) == (False, "stale")
    assert s.generation == 1 and s.playing is True
    assert s.command("d", "1", 1, "pause", 4) == (True, "") and s.position(99) == 4.0 and s.playing is False


@pytest.mark.parametrize("arg,bad", [(None, True), (float("nan"), True), (-9, False), (1e9, False)])
def test_seek_arguments(arg, bad):
    s = ss.Session("m", 60, 0)
    result = s.command("c", "1", 0, "seek", 0, arg)
    if bad:
        assert result == (False, "bad_arg") and s.generation == 0
    else:
        assert result[0] is True and s.position(0) == (0.0 if arg < 0 else 60.0)


def test_seek_keeps_play_state_and_pause_after_seek_stays_paused():
    s = ss.Session("m", 100, 0)
    s.command("c", "1", 0, "seek", 0, 30)
    assert s.playing is False and s.position(5) == 30.0
    s.command("c", "2", 1, "play", 5)
    s.command("c", "3", 2, "seek", 7, 10)
    assert s.playing is True and s.position(9) == 12.0


def test_seen_window_evicts_oldest_so_ancient_ids_may_repeat(monkeypatch):
    monkeypatch.setattr(ss, "SEEN_MAX", 2)
    s = ss.Session("m", 10, 0)
    for i in range(3):
        assert s.command("c", str(i), i, "pause", 0)[0]
    assert len(s._seen) == 2 and "c:0" not in s._seen
    assert s.command("c", "2", 3, "pause", 0) == (False, "duplicate")
    assert s.command("c", "0", 3, "pause", 0)[0] is True


def test_clock_prefers_lowest_rtt_ignores_negative_and_keeps_bounded():
    c = ss.Clock(keep=2)
    assert c.offset == 0.0 and c.server_now(5) == 5
    c.sample(10, 100, 9)                                   # receive before send: dropped
    assert c.samples == []
    c.sample(0, 50, 4)                                     # rtt 4, offset 50 + 2 - 4 = 48
    c.sample(0, 50, 2)                                     # rtt 2, offset 50 + 1 - 2 = 49
    c.sample(0, 50, 8)
    assert c.samples == [(2, 49.0), (4, 48.0)] and c.offset == 49.0 and c.server_now(1) == 50.0


@pytest.mark.parametrize("drift,nudging,mode,rate", [
    (0.0, False, "ok", 1.0), (0.2499, False, "ok", 1.0), (0.25, False, "nudge", 0.95), (-0.25, False, "nudge", 1.05),
    (0.2, True, "nudge", 0.95), (0.0999, True, "ok", 1.0), (0.1, True, "nudge", 0.95),
    (2.0, False, "nudge", 0.95), (-2.0, False, "nudge", 1.05), (2.01, False, "seek", 1.0), (-30, True, "seek", 1.0)])
def test_correction(drift, nudging, mode, rate):
    assert ss.correction(drift, nudging) == {"mode": mode, "rate": rate}
