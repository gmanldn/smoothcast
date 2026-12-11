"""Removing the playing item still lets the room advance to what followed it (#5990)."""
from __future__ import annotations

import os
import pathlib
import sys
from types import SimpleNamespace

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
