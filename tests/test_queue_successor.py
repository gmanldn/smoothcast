"""Removing the playing item still lets the room advance to what followed it (#5990)."""
from __future__ import annotations

import os
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import playback_state
import queue_successor
import receiver_watch
import room_service
import session_plan

A, B, C, D = "/m/a.mkv", "/m/b.mkv", "/m/c.mkv", "/m/d.mkv"
CFG = {"autonext": True}


def _room(items=(A, B, C, D)):
    room = room_service.RoomService()
    for index, item in enumerate(items):
        assert room.command({"kind": "add", "key": f"add{index}", "item": item})["ok"]
    return room


def _queue(room):
    return room._queue_paths()


def test_next_media_continues_with_the_remembered_successor():
    assert playback_state.next_media(B, [A, C], repeat_current=False, auto_next=True) is None
    assert playback_state.next_media(B, [A, C], repeat_current=False, auto_next=True,
                                     successor=C) == C
    assert playback_state.next_media(B, [A, C], repeat_current=False, auto_next=False,
                                     successor=C) is None
    assert playback_state.next_media(B, [A, C], repeat_current=False, auto_next=True,
                                     successor=D) is None  # successor no longer queued


def test_finish_plan_uses_the_successor_of_a_removed_item():
    plan = session_plan.finish_plan(B, [A, C], repeat_current=False, auto_next=True,
                                    repeat_all=False, successor=C)
    assert plan == session_plan.FinishPlan(pathlib.Path(C), "Up next: c.mkv")


def test_headless_single_remove_command_remembers_the_successor():
    room = _room()
    assert room.command({"kind": "remove", "key": "rm", "item": B})["ok"]
    queue = _queue(room)
    assert queue == [A, C, D]
    successor = room.successors.after(B, queue)
    assert successor == C
    assert receiver_watch.next_item(B, queue, CFG, successor=successor) == C


def test_batch_remove_remembers_successors_across_removed_neighbours():
    room = _room()
    room.submit_queue("batch", "remove_many", [B, C])
    queue = _queue(room)
    assert queue == [A, D]
    assert room.successors.after(B, queue) == D
    assert room.successors.after(C, queue) == D


def test_removing_the_last_item_leaves_no_successor():
    room = _room()
    assert room.command({"kind": "remove", "key": "rm", "item": D})["ok"]
    assert room.successors.after(D, _queue(room)) is None


def test_clear_forgets_nothing_playable():
    room = _room()
    assert room.command({"kind": "clear", "key": "clr"})["ok"]
    assert room.successors.after(B, _queue(room)) is None


def test_requeued_item_is_found_in_the_queue_not_via_the_memory():
    room = _room()
    assert room.command({"kind": "remove", "key": "rm", "item": B})["ok"]
    assert room.command({"kind": "add", "key": "readd", "item": B})["ok"]
    assert room.successors.after(B, _queue(room)) is None


def test_desktop_host_helper_reads_the_room_memory():
    import room_events
    live = [A, B, C, D]
    room = room_service.RoomService(queue_store=room_events.QueueStore(live))
    room.submit_queue("one", "remove", 1)  # the desktop removes by index
    host = SimpleNamespace(queue=live, _room_service=room)
    assert host.queue == [A, C, D]
    assert queue_successor.removed_successor(host, B) == C
    assert queue_successor.removed_successor(host, A) is None
    assert queue_successor.removed_successor(SimpleNamespace(queue=[A]), B) is None


def test_memory_is_bounded():
    memory = queue_successor.SuccessorMemory(limit=3)
    for index in range(10):
        memory.note([f"/x{index}", "/keep"], ["/keep"])
    assert len(memory._successor) == 3


@pytest.fixture(params=["headless", "desktop"])
def successor_room(request):
    if request.param == "headless":
        return _room()
    import room_events
    return room_service.RoomService(queue_store=room_events.QueueStore([A, B, C, D]))


def test_sequential_removals_follow_the_surviving_successor(successor_room):
    room = successor_room
    for item, following in [(B, C), (C, D), (D, None)]:
        assert room.command({"kind": "remove", "key": "remove-" + item, "item": item})["ok"]
        queue = _queue(room)
        assert room.successors.after(B, queue) == following
        assert receiver_watch.next_item(B, queue, CFG,
                                        successor=room.successors.after(B, queue)) == following
    assert _queue(room) == [A]


def test_stale_and_replayed_removals_do_not_change_successor(successor_room):
    room = successor_room
    command = {"kind": "remove", "key": "remove-b", "item": B}
    removed = room.command(command)
    assert removed["ok"]
    stale = room.command({"kind": "remove", "key": "stale-c", "item": C,
                          "base_revision": removed["revision"] - 1})
    assert not stale["ok"] and stale["reason"] == "stale_revision"
    assert _queue(room) == [A, C, D]
    assert room.successors.after(B, _queue(room)) == C
    assert room.command({"kind": "add", "key": "readd-b", "item": B})["ok"]
    replay = room.command(command)
    assert replay["ok"] and replay["duplicate"]
    assert _queue(room) == [A, C, D, B]
    assert room.successors.after(B, _queue(room)) is None
    assert room.command({"kind": "remove", "key": "remove-b-again", "item": B})["ok"]
    assert room.successors.after(B, _queue(room)) is None


@pytest.mark.parametrize("repeat_current,auto_next,repeat_all,expected", [
    (True, False, False, B),
    (True, True, True, B),
    (False, False, True, None),
    (False, True, False, C),
    (False, True, True, C),
])
def test_removed_item_obeys_playback_policy(repeat_current, auto_next, repeat_all, expected):
    assert playback_state.next_media(
        B, [A, C], repeat_current=repeat_current, auto_next=auto_next,
        repeat_all=repeat_all, successor=C,
    ) == expected


def test_only_removed_items_are_remembered_and_their_successor_skips_other_removals():
    memory = queue_successor.SuccessorMemory()
    memory.note([A, B, C, D], [A, D])
    assert memory._successor == {B: D, C: D}
    small = queue_successor.SuccessorMemory(limit=2)
    small.note(["/r", "/k", "/l"], ["/k", "/l"])
    assert small.after("/r", ["/k", "/l"]) == "/k"      # survivors must not crowd the removed item out


def test_memory_evicts_the_oldest_and_a_renoted_item_counts_as_newest():
    memory = queue_successor.SuccessorMemory(limit=3)
    for index in range(4):
        memory.note([f"/x{index}", "/keep"], ["/keep"])
    assert memory.after("/x0", ["/keep"]) is None
    assert memory.after("/x3", ["/keep"]) == "/keep"
    memory = queue_successor.SuccessorMemory(limit=2)
    for name in ("/a", "/b", "/a", "/c"):
        memory.note([name, "/keep"], ["/keep"])
    assert memory.after("/a", ["/keep"]) == "/keep"
    assert memory.after("/b", ["/keep"]) is None


def test_empty_item_has_no_successor():
    memory = queue_successor.SuccessorMemory()
    memory.note(["", "/keep"], ["/keep"])
    assert memory.after("", ["/keep"]) is None and memory.after(None, ["/keep"]) is None


def test_a_cycle_in_the_memory_terminates_without_a_successor():
    import signal
    memory = queue_successor.SuccessorMemory()
    memory.note([A, B], [B])
    memory.note([B, A], [A])
    assert memory._successor == {A: B, B: A}

    def _stuck(*_):
        raise AssertionError("successor walk did not terminate on a cycle")
    previous = signal.signal(signal.SIGALRM, _stuck)
    signal.alarm(5)
    try:
        assert memory.after(A, [C]) is None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
