"""Completion receipts yield routine batches without starving ordinary work."""
from types import SimpleNamespace

import pytest

import mesh_udp


def run_bounded(loop, monkeypatch):
    """Retain real selector semantics; fail instead of hanging on lost progress."""
    select = loop._selector.select
    turns = 0

    def bounded_select(timeout):
        nonlocal turns
        turns += 1
        assert turns <= 8, "scheduler did not finish within its turn budget"
        return select(timeout)

    monkeypatch.setattr(loop._selector, "select", bounded_select)
    loop._running = True
    loop._run()


@pytest.mark.parametrize("lane", ["completion", "urgent"])
def test_new_priority_admission_interrupts_routine_batch(monkeypatch, lane):
    loop = mesh_udp.MeshLoop()
    monkeypatch.setattr(mesh_udp, "time", SimpleNamespace(monotonic=lambda: 100.0))
    seen = []
    admission = getattr(loop, "call_soon_" + lane)

    def first():
        seen.append("first")
        assert admission(lambda: seen.append(lane))

    try:
        assert loop.call_soon_threadsafe(first)
        for i in range(mesh_udp.MAX_TIMERS_PER_TURN * 2):
            assert loop.call_soon_threadsafe(lambda i=i: seen.append(i))
        assert loop.call_soon_threadsafe(lambda: setattr(loop, "_running", False))
        run_bounded(loop, monkeypatch)
        assert seen == ["first", lane, *range(mesh_udp.MAX_TIMERS_PER_TURN * 2)]
    finally:
        loop.stop()


def test_completion_backlog_still_allows_one_due_timer_per_turn(monkeypatch):
    loop = mesh_udp.MeshLoop()
    monkeypatch.setattr(mesh_udp, "time", SimpleNamespace(monotonic=lambda: 100.0))
    seen = []
    limit = mesh_udp.MAX_COMPLETIONS_PER_TURN

    def receipt(i):
        seen.append(i)
        if i == limit * 2 - 1:
            loop._running = False

    try:
        for i in range(limit * 2):
            assert loop.call_soon_completion(lambda i=i: receipt(i))
        assert loop.call_soon_threadsafe(lambda: seen.append("timer"))
        run_bounded(loop, monkeypatch)
        assert seen == [*range(limit), "timer", *range(limit, limit * 2)]
    finally:
        loop.stop()
