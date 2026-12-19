"""Extra branch coverage for the bounded buffer-health history (#133)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import buffer_health as bh


@pytest.mark.parametrize("value,expected", [
    (0, 0.0), ("1.5", 1.5), (-2, -2.0), (True, 1.0),
    (10**9, bh.MAX_AHEAD_SECONDS), (-(10**9), -bh.MAX_AHEAD_SECONDS),
    (bh.MAX_AHEAD_SECONDS, bh.MAX_AHEAD_SECONDS), (3600.0001, bh.MAX_AHEAD_SECONDS),
    (None, None), ("abc", None), ("", None), ([], None), (float("nan"), None),
    (float("inf"), None), (float("-inf"), None), ("nan", None), ("inf", None),
])
def test_ahead_sanitising(value, expected):
    assert bh._ahead(value) == expected


@pytest.mark.parametrize("value,expected", [
    (3, 3), ("7", 7), (3.9, 3), (-4, 0), (0, 0), (None, 0), ("x", 0), ("1.5", 0),
    (float("inf"), 0), (float("nan"), 0), ([], 0), (True, 1),
])
def test_segment_sanitising(value, expected):
    assert bh._segments(value) == expected


@pytest.mark.parametrize("limit", [0, -1, 1.5, "10", None, True])
def test_limit_must_be_positive_int(limit):
    with pytest.raises(ValueError):
        bh.BufferHealth(limit)


def test_limit_is_clamped_to_max_samples():
    h = bh.BufferHealth(10**6)
    for i in range(bh.MAX_SAMPLES + 5):
        h.sample(i, i)
    assert len(h.samples) == bh.MAX_SAMPLES
    assert h.samples[0][1] == 5


def test_small_limit_drops_oldest_but_stall_counter_keeps_total():
    h = bh.BufferHealth(2)
    h.sample(1, 1, stalled=True)
    h.sample(2, 2)
    h.sample(3, 3)
    assert h.ahead_series() == (2.0, 3.0)
    assert h.stall_count == 1 and h.stall_positions() == ()


def test_empty_state():
    h = bh.BufferHealth()
    assert (h.active, h.latest(), h.samples, h.stall_count) == (False, None, (), 0)
    assert h.ahead_series() == () and h.segment_series() == () and h.stall_positions() == ()
    assert h.summary() == "No measured HLS buffer history yet."


def test_series_and_stall_positions():
    h = bh.BufferHealth()
    h.sample(1, 2)
    h.sample(None, 3, stalled=True)
    h.sample("bad", "bad", stalled=1)
    h.sample(-1, 4, stalled=0)
    assert h.active is True
    assert h.ahead_series() == (1.0, None, None, -1.0)
    assert h.segment_series() == (2, 3, 0, 4)
    assert h.stall_positions() == (1, 2) and h.stall_count == 2
    assert h.latest() == (-1.0, 4, False)
    assert isinstance(h.samples, tuple)


def test_clear_resets_everything():
    h = bh.BufferHealth()
    h.sample(1, 1, stalled=True)
    h.clear()
    assert (h.active, h.stall_count, h.samples) == (False, 0, ())
    h.sample(2, 2)
    assert h.stall_count == 0


@pytest.mark.parametrize("ahead,segments,stalls,text", [
    (2.25, 1, 0, "Latest 2.2 s ahead; 1 HLS segment available; 0 watchdog restarts."),
    (0, 2, 1, "Latest 0.0 s ahead; 2 HLS segments available; 1 watchdog restart."),
    (-3.04, 0, 2, "Latest 3.0 s behind; 0 HLS segments available; 2 watchdog restarts."),
    (None, 5, 0, "Latest buffer unavailable; 5 HLS segments available; 0 watchdog restarts."),
])
def test_summary_wording(ahead, segments, stalls, text):
    h = bh.BufferHealth()
    for _ in range(stalls):
        h.sample(0, 0, stalled=True)
    h.sample(ahead, segments)
    assert h.summary() == text
