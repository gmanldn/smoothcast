"""Completion receipts yield routine batches without starving ordinary work."""
from types import SimpleNamespace

import pytest

import mesh_udp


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
        loop._running = True
        loop._run()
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
        loop._running = True
        loop._run()
        assert seen == [*range(limit), "timer", *range(limit, limit * 2)]
    finally:
        loop.stop()
