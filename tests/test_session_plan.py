"""GTK-free session decisions (#2007 step 2): pure tests plus a gi-blocked import."""
from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

import session_plan

ROOT = pathlib.Path(__file__).resolve().parents[1]
Q = ["/m/a.mkv", "/m/b.mkv", "/m/c.mkv"]


def test_next_target_walks_the_queue_and_stops_at_the_end():
    assert session_plan.next_target(Q, "/m/a.mkv") == pathlib.Path("/m/b.mkv")
    assert session_plan.next_target(Q, "/m/c.mkv") is None
    assert session_plan.next_target(Q, "/elsewhere.mkv") is None
    assert session_plan.next_target(Q, None) is None
    assert session_plan.next_target([], "/m/a.mkv") is None


def test_prev_plan_goes_back_else_restarts_the_current_item():
    assert session_plan.prev_plan(Q, "/m/c.mkv") == session_plan.PrevPlan(path=pathlib.Path("/m/b.mkv"))
    first = session_plan.prev_plan(Q, "/m/a.mkv")
    assert first.path is None and first.restart is True
    assert session_plan.prev_plan(Q, "/elsewhere.mkv").restart is True   # not queued: rewind
    assert session_plan.prev_plan(Q, None) == session_plan.PrevPlan()    # nothing playing: no-op


@pytest.mark.parametrize("value,expected", [
    (1, 1.0), (0, 0.05), (-3, 0.05), (0.01, 0.05), (40, 40.0), (1000, 40.0), ("1.5", 1.5)])
def test_speed_is_clamped(value, expected):
    assert session_plan.clamp_speed(value) == expected


def test_finish_plan_orders_repeat_one_then_advance_then_wrap():
    plan = session_plan.finish_plan("/m/a.mkv", Q, repeat_current=True, auto_next=True, repeat_all=False)
    assert plan == session_plan.FinishPlan(pathlib.Path("/m/a.mkv"), "Repeating: a.mkv")
    plan = session_plan.finish_plan("/m/a.mkv", Q, repeat_current=False, auto_next=True, repeat_all=False)
    assert plan == session_plan.FinishPlan(pathlib.Path("/m/b.mkv"), "Up next: b.mkv")
    off = session_plan.finish_plan("/m/a.mkv", Q, repeat_current=False, auto_next=False, repeat_all=False)
    assert off == session_plan.FinishPlan()
    end = session_plan.finish_plan("/m/c.mkv", Q, repeat_current=False, auto_next=True, repeat_all=False)
    assert end.next_path is None
    wrap = session_plan.finish_plan("/m/c.mkv", Q, repeat_current=False, auto_next=True, repeat_all=True)
    assert wrap == session_plan.FinishPlan(pathlib.Path("/m/a.mkv"), "Up next: a.mkv")
    assert session_plan.finish_plan(None, Q, repeat_current=True, auto_next=True, repeat_all=True).next_path is None


def test_attempt_history_keeps_the_last_sixteen_newest_last():
    tried: list = []
    for index in range(20):
        tried = session_plan.record_attempt(tried, "TV", f"mode{index}")
    assert len(tried) == 16 and tried[0] == ("TV", "mode4") and tried[-1] == ("TV", "mode19")
    assert session_plan.record_attempt([("a", "direct")], "b", "hls") == [("a", "direct"), ("b", "hls")]


def test_session_plan_imports_with_gi_blocked():
    code = ("import sys\n"
            "class B:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] == 'gi':\n"
            "            raise ImportError(name)\n"
            "sys.meta_path.insert(0, B())\n"
            f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "import session_plan\n"
            "assert not [m for m in sys.modules if m.split('.')[0] == 'gi']\n")
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-1000:]
