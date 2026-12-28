"""SCR-Q4 (#9374): an acknowledged queue edit survives a killed daemon."""
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import headless_state
import room_checkpoint
import room_journal
import room_service
import room_store as rs

SRC = str(Path(__file__).resolve().parent.parent / "src")


def core(tmp_path):
    """A restarted daemon's queue: a fresh room restored from what is on disk."""
    owner = SimpleNamespace(room=room_service.RoomService(), has_receiver=False)
    checkpoint = headless_state.QueueCheckpoint(owner, tmp_path / "room-checkpoint.json")
    checkpoint.restore()
    return owner.room, checkpoint


def films(tmp_path, names="abcd"):
    paths = []
    for name in names:
        path = tmp_path / f"{name}.mp4"
        path.write_bytes(b"x")
        paths.append(str(path))
    return paths


def edit(room, payload, key="edit"):
    return room.command({"key": key, **payload})


def seeded(tmp_path):
    room, checkpoint = core(tmp_path)
    for n, path in enumerate(films(tmp_path, "abc")):
        assert edit(room, {"kind": "add", "item": path}, f"seed{n}")["ok"]
    assert checkpoint.save()
    return room, checkpoint


CHILD = """
import os, signal, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
import room_journal
from test_room_journal_durability import core, edit, films
tmp, point, kind = Path(sys.argv[3]), sys.argv[4], sys.argv[5]
room, checkpoint = core(tmp)
a, b, c, d = films(tmp)
payload = {"add": {"kind": "add", "item": d}, "remove": {"kind": "remove", "item": b},
           "move": {"kind": "move", "item": c, "index": 0}}[kind]
die = lambda *_: os.kill(os.getpid(), signal.SIGKILL)
wait = room_journal.RoomJournal.wait
if point == "before_append":
    room_journal.RoomJournal.stage = die
elif point == "before_fsync":
    os.fsync = die
elif point == "before_ack":  # synced and marked, the writer not yet told
    room_journal.RoomJournal.wait = lambda *args: wait(*args) or die()
assert edit(room, payload)["ok"]
die()  # acknowledged, and killed before any checkpoint save
"""


@pytest.mark.skipif(os.name == "nt", reason="SIGKILL")
@pytest.mark.parametrize("kind", ["add", "move", "remove"])
@pytest.mark.parametrize("point", ["before_append", "before_fsync", "before_ack", "after_ack"])
def test_a_killed_daemon_restarts_with_the_queue_before_or_after_never_a_mix(tmp_path, point, kind):
    seeded(tmp_path)
    a, b, c, d = films(tmp_path)
    tests = str(Path(__file__).resolve().parent)
    child = subprocess.run([sys.executable, "-c", CHILD, SRC, tests, str(tmp_path), point, kind],
                           capture_output=True, text=True, timeout=60,
                           env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
    assert child.returncode == -signal.SIGKILL, child.stderr
    before = [a, b, c]
    after = {"add": [a, b, c, d], "remove": [a, c], "move": [c, a, b]}[kind]
    restarted = core(tmp_path)[1].queue
    if point == "after_ack":
        assert restarted == after
    elif point == "before_append":
        assert restarted == before
    else:
        assert restarted in (before, after)


def test_a_torn_tail_keeps_every_acknowledged_edit(tmp_path):
    seeded(tmp_path)
    with (tmp_path / room_journal.JOURNAL_NAME).open("ab") as handle:
        handle.write(b"0000 {torn")
    assert core(tmp_path)[1].queue == films(tmp_path, "abc")


def test_a_bit_flip_is_preserved_aside_and_the_checkpoint_queue_stays_editable(tmp_path, capsys):
    seeded(tmp_path)
    journal = tmp_path / room_journal.JOURNAL_NAME
    damaged = journal.read_bytes().replace(b'"seq":2', b'"seq":7')
    journal.write_bytes(damaged)
    room, checkpoint = core(tmp_path)
    assert checkpoint.queue == films(tmp_path, "abc")
    assert (tmp_path / (room_journal.JOURNAL_NAME + ".tail-quarantine")).read_bytes() == damaged
    assert "saved aside" in capsys.readouterr().err
    assert edit(room, {"kind": "clear"})["ok"]
    assert core(tmp_path)[1].queue == []


def test_a_cleared_queue_stays_cleared_when_the_checkpoint_is_stale(tmp_path):
    room, _checkpoint = seeded(tmp_path)
    assert edit(room, {"kind": "clear"})["ok"]  # killed before the checkpoint save
    assert core(tmp_path)[1].queue == []


def test_a_queue_saved_by_the_window_supersedes_an_older_journal(tmp_path):
    seeded(tmp_path)
    a, b, c = films(tmp_path, "abc")
    room_checkpoint.write_checkpoint(tmp_path / "room-checkpoint.json", [c])
    assert core(tmp_path)[1].queue == [c]


def test_an_unmounted_item_is_not_forgotten_by_a_restart(tmp_path):
    seeded(tmp_path)
    a, b, c = films(tmp_path, "abc")
    os.rename(b, b + ".away")
    assert core(tmp_path)[1].queue == [a, c]
    os.rename(b + ".away", b)
    assert core(tmp_path)[1].queue == [a, b, c]


@pytest.mark.parametrize("batch", [False, True])
def test_a_failed_write_refuses_the_edit_and_leaves_memory_and_disk_agreeing(tmp_path, monkeypatch, batch):
    room, checkpoint = seeded(tmp_path)
    a, b, c = films(tmp_path, "abc")
    real = os.fsync

    def full(_fd):
        monkeypatch.setattr(os, "fsync", real)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    if batch:
        with pytest.raises(rs.JournalWriteError):
            room.submit_queue("bulk", "remove_many", [a, c])
    else:
        assert edit(room, {"kind": "remove", "item": a})["reason"] == "journal_unavailable"
    assert checkpoint.queue == [a, b, c] == core(tmp_path)[1].queue


def test_a_batch_is_one_durable_step(tmp_path):
    room, _checkpoint = seeded(tmp_path)
    a, b, c = films(tmp_path, "abc")
    assert room.submit_queue("bulk", "remove_many", [a, c])
    assert edit(room, {"kind": "add", "item": a})["ok"]
    assert core(tmp_path)[1].queue == [b, a]


def test_a_long_history_is_compacted_and_revisions_keep_rising(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "COMPACT_RECORDS", 8)
    room, _checkpoint = seeded(tmp_path)
    a, b, c = films(tmp_path, "abc")
    for n in range(40):
        assert edit(room, {"kind": "move", "item": c if n % 2 else b, "index": 0}, f"m{n}")["revision"] == 4 + n
    assert len(room_journal.RoomJournal(tmp_path / room_journal.JOURNAL_NAME).recover()) <= 8
    assert edit(room, {"kind": "move", "item": b, "index": 0}, "m0")["duplicate"]
    assert core(tmp_path)[1].queue == [c, b, a]
