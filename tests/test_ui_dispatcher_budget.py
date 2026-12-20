"""Deterministic tests of UI dispatcher budgets; no GTK required."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ui_dispatcher import CoalescingDispatcher


def test_time_budget_yields_without_losing_fifo():
    now, scheduled, seen = [0.0], [], []
    dispatch = CoalescingDispatcher(scheduled.append, clock=lambda: now[0])
    def callback(i):
        seen.append(i)
        now[0] += 0.006
    for i in range(3):
        dispatch(lambda i=i: callback(i))
    assert len(scheduled) == 1
    for i in range(3):
        assert scheduled.pop(0)() is False
        assert seen == list(range(i + 1))
    assert scheduled == []


def test_enqueue_during_flush_has_one_continuation_and_preserves_order():
    scheduled, seen = [], []
    dispatch = CoalescingDispatcher(scheduled.append, batch_size=1)
    def first():
        seen.append(1)
        dispatch(lambda: seen.append(3))
        assert not scheduled
    dispatch(first)
    dispatch(lambda: seen.append(2))
    while scheduled:
        assert len(scheduled) == 1
        scheduled.pop(0)()
    assert seen == [1, 2, 3]


def test_shutdown_inside_callback_discards_remaining_deliveries():
    scheduled, seen = [], []
    dispatch = CoalescingDispatcher(scheduled.append)
    dispatch(dispatch.shutdown)
    dispatch(lambda: seen.append("late"))
    scheduled.pop(0)()
    dispatch(lambda: seen.append("later"))
    assert not seen and not scheduled


def test_exceptions_are_bounded_and_do_not_strand_delivery():
    scheduled, seen = [], []
    dispatch = CoalescingDispatcher(scheduled.append, clock=lambda: 0)
    def fail():
        raise RuntimeError("callback failed")
    for _ in range(100):
        dispatch(fail)
    dispatch(lambda: seen.append("done"))
    while scheduled:
        scheduled.pop(0)()
    assert seen == ["done"] and len(dispatch.errors) == 64
