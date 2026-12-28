"""SCR-Q5 (#9375): edits share an fsync and are acknowledged only once it covers them."""
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import room_journal
import room_service
import room_store as rs
from test_room_journal_durability import SRC, core, edit, films, seeded

WAIT = 30  # seconds; only reached when something is stuck


class HeldSync:
    """The first ``fsync`` blocks until released, then optionally fails."""

    def __init__(self, monkeypatch, fail=False):
        self.entered, self.release, self.fail = threading.Event(), threading.Event(), fail
        self.real, self.first = os.fsync, True
        monkeypatch.setattr(os, "fsync", self)

    def __call__(self, fd):
        first, self.first = self.first, False
        if first:
            self.entered.set()
            assert self.release.wait(WAIT)
            if self.fail:
                raise OSError(28, "No space left on device")
        self.real(fd)


def in_thread(function, *args):
    answer = []
    thread = threading.Thread(target=lambda: answer.append(function(*args)), daemon=True)
    thread.start()
    return thread, answer


def until(condition):
    pause = threading.Event()
    for _ in range(WAIT * 200):
        if condition():
            return
        pause.wait(0.005)
    raise AssertionError("condition never held")


def test_no_edit_or_retry_is_acknowledged_before_its_sync_and_the_room_stays_readable(tmp_path, monkeypatch):
    room, _checkpoint = seeded(tmp_path)
    a, b, c, d = films(tmp_path)
    held = HeldSync(monkeypatch)
    first, one = in_thread(edit, room, {"kind": "add", "item": d}, "one")
    assert held.entered.wait(WAIT)
    second, two = in_thread(edit, room, {"kind": "remove", "item": a}, "two")
    until(lambda: room.queue_revision() == 5)  # answers: the room lock is not held
    retry, again = in_thread(edit, room, {"kind": "add", "item": d}, "one")
    retry.join(0.2)
    assert not one and not two and not again
    held.release.set()
    for thread in (first, second, retry):
        thread.join(WAIT)
    assert one[0]["ok"] and two[0]["ok"] and again[0]["duplicate"] and again[0]["ok"]
    assert room.queue.journal.commits >= 2  # "two" was written mid-sync: the next one covers it
    assert core(tmp_path)[1].queue == [b, c, d]


def test_a_failed_group_sync_refuses_every_edit_stacked_on_it(tmp_path, monkeypatch):
    room, checkpoint = seeded(tmp_path)
    a, b, c, d = films(tmp_path)
    held = HeldSync(monkeypatch, fail=True)
    first, one = in_thread(edit, room, {"kind": "add", "item": d}, "one")
    assert held.entered.wait(WAIT)
    second, two = in_thread(edit, room, {"kind": "remove", "item": d}, "two")
    until(lambda: room.queue_revision() == 5)
    retry, again = in_thread(edit, room, {"kind": "add", "item": d}, "one")
    retry.join(0.2)
    held.release.set()
    for thread in (first, second, retry):
        thread.join(WAIT)
    for answer in (one, two, again):
        assert not answer[0]["ok"] and answer[0]["reason"] == "journal_unavailable", answer
    assert checkpoint.queue == [a, b, c] and room.queue_revision() == 3
    assert core(tmp_path)[1].queue == [a, b, c]


def test_a_failed_group_is_dropped_and_the_next_edit_is_accepted(tmp_path, monkeypatch):
    room, checkpoint = seeded(tmp_path)
    a, b, c, d = films(tmp_path)
    held = HeldSync(monkeypatch, fail=True)
    held.release.set()
    assert edit(room, {"kind": "add", "item": d}, "one")["reason"] == "journal_unavailable"
    assert edit(room, {"kind": "add", "item": d}, "one")["ok"]  # nothing was kept, not even the key
    assert checkpoint.queue == [a, b, c, d] == core(tmp_path)[1].queue


def test_an_unpublished_commit_mark_refuses_the_group_and_fences_the_writer(tmp_path, monkeypatch):
    room, checkpoint = seeded(tmp_path)
    a, b, c, d = films(tmp_path)

    def broken(*_args):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(room.queue.journal, "_write_commit", broken)
    assert edit(room, {"kind": "add", "item": d}, "one")["reason"] == "journal_uncertain"
    assert checkpoint.queue == [a, b, c]
    assert edit(room, {"kind": "add", "item": d}, "two")["reason"] == "journal_uncertain"  # until restart


def _concurrent(room, writers, each, make):
    results = []

    def writer(number):
        for step in range(each):
            results.append(make(room, number, step))

    threads = [threading.Thread(target=writer, args=(n,), daemon=True) for n in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    assert len(results) == writers * each
    return results


def _add(room, number, step):
    return edit(room, {"kind": "add", "item": f"/films/{number}-{step}"}, f"{number}:{step}")


def test_concurrent_writers_share_syncs_and_keep_commit_order(tmp_path, monkeypatch):
    monkeypatch.setattr(room_journal, "GROUP_WINDOW", 0.05)
    room = room_service.RoomService()
    room.start_journal(tmp_path / "journal.log")
    assert all(r["ok"] for r in _concurrent(room, 8, 5, _add))
    assert room.queue.journal.commits <= 10  # 40 edits, at least four to a sync
    assert room_journal.open_store(tmp_path / "journal.log").queue == room.queue.queue


def test_no_sync_runs_under_the_room_lock_even_for_batches_and_compaction(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "COMPACT_RECORDS", 6)
    room = room_service.RoomService()
    room.start_journal(tmp_path / "journal.log")

    class Owned:
        def __init__(self):
            self.lock, self.owner = threading.Lock(), None

        def __enter__(self):
            self.lock.acquire()
            self.owner = threading.get_ident()

        def __exit__(self, *_exc):
            self.owner = None
            self.lock.release()

    room._lock = Owned()
    under_lock, real = [], os.fsync

    def checked(fd):
        under_lock.append(room._lock.owner == threading.get_ident())
        real(fd)

    monkeypatch.setattr(os, "fsync", checked)

    def mixed(room, number, step):
        answer = _add(room, number, step)
        if step % 3 == 2:
            assert room.submit_queue(f"bulk{number}:{step}", "remove_many", [f"/films/{number}-{step}"])
        return answer

    assert all(r["ok"] for r in _concurrent(room, 4, 9, mixed))
    assert under_lock and not any(under_lock)
    assert room_journal.open_store(tmp_path / "journal.log").queue == room.queue.queue


def test_nul_fill_beyond_the_mark_is_a_torn_group_not_damaged_history(tmp_path):
    seeded(tmp_path)
    journal = tmp_path / room_journal.JOURNAL_NAME
    acknowledged = journal.read_bytes()
    later = room_journal.encode(rs.Event(5, rs.ADD, "/films/late", ""), "late")
    journal.write_bytes(acknowledged + b"\0" * 40 + b"\n" + later)
    assert core(tmp_path)[1].queue == films(tmp_path, "abc")
    assert not (tmp_path / (room_journal.JOURNAL_NAME + ".tail-quarantine")).exists()


CHILD = """
import json, os, signal, sys, threading
sys.path[:0] = [sys.argv[1]]
import room_journal, room_service
path, point = sys.argv[2], sys.argv[3]
out = threading.Lock()
def say(*words):
    with out:
        os.write(1, (json.dumps(words) + "\\n").encode())
die = lambda *_: os.kill(os.getpid(), signal.SIGKILL)
room = room_service.RoomService()
room.start_journal(path)
journal = room.queue.journal
stage, commit_mark, calls = journal.stage, journal._write_commit, []
def staged(event, key):  # under the room lock, so printed in commit order
    say("staged", event.item)
    return stage(event, key)
journal.stage = staged
def third(real):
    def run(*args):
        calls.append(1)
        if len(calls) == 3:
            die()
        return real(*args)
    return run
if point == "written_before_sync":
    real_sleep = room_journal.time.sleep
    def window(seconds):
        real_sleep(0.05)
        calls.append(1)
        if len(calls) == 3:
            die()
    room_journal.time.sleep = window
elif point == "synced_before_mark":
    journal._write_commit = third(commit_mark)
elif point == "marked_before_ack":
    def marked(*args):
        commit_mark(*args)
        calls.append(1)
        if len(calls) == 3:
            die()
    journal._write_commit = marked
def writer(number):
    for step in range(20):
        item = f"/films/{number}-{step}"
        if room.command({"kind": "add", "key": item, "item": item})["ok"]:
            say("acked", item)
threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
"""


@pytest.mark.skipif(os.name == "nt", reason="SIGKILL")
@pytest.mark.parametrize("point", ["written_before_sync", "synced_before_mark", "marked_before_ack"])
def test_a_daemon_killed_mid_group_keeps_every_acknowledged_edit_in_order(tmp_path, point):
    path = tmp_path / "journal.log"
    child = subprocess.run([sys.executable, "-c", CHILD, SRC, str(path), point],
                           capture_output=True, text=True, timeout=60,
                           cwd=str(Path(__file__).parent))
    assert child.returncode == -signal.SIGKILL, child.stderr
    said = [json.loads(line) for line in child.stdout.splitlines()]
    staged = [item for word, item in said if word == "staged"]
    acked = {item for word, item in said if word == "acked"}
    restored = [item for item, _title in room_journal.open_store(path).queue]
    assert acked and acked <= set(restored), (acked, restored)
    assert restored == staged[:len(restored)]
