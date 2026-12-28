"""Corrupt or replayed room events must fail loudly and atomically (#695)."""
import pytest

import room_journal
from room_store import ADD, CLEAR, MOVE, REMOVE, Event, Replica, apply, replay


def ev(seq, kind, item="", title="", index=-1):
    return Event(seq, kind, item, title, index)


BAD = [
    ev(1, "explode", "a"),
    ev(1, ADD, ""),
    ev(1, ADD, None),
    ev(1, ADD, "a", title=None),
    ev(1, ADD, "a", index="0"),
    ev(1, ADD, "a", index=True),
    ev(1, REMOVE, "ghost"),
    ev(1, MOVE, "ghost", index=0),
    ev(True, ADD, "a"),
    ev(0, ADD, "a"),
    "not an event",
    None,
]


@pytest.mark.parametrize("event", BAD, ids=repr)
def test_apply_rejects_malformed_event_without_mutation(event):
    queue = [("x", "X")]
    with pytest.raises(ValueError):
        apply(queue, event)
    assert queue == [("x", "X")]


def test_duplicate_add_is_rejected():
    with pytest.raises(ValueError):
        replay([ev(1, ADD, "a"), ev(2, ADD, "a")])


def test_clear_always_valid_and_remove_after_clear_is_corrupt():
    assert replay([ev(1, ADD, "a"), ev(2, CLEAR)]) == []
    with pytest.raises(ValueError):
        replay([ev(1, ADD, "a"), ev(2, CLEAR), ev(3, REMOVE, "a")])


def test_replica_ingest_is_atomic_on_a_bad_event():
    replica = Replica()
    assert replica.ingest([ev(1, ADD, "a", "A")])
    assert not replica.ingest([ev(2, ADD, "b", "B"), ev(3, REMOVE, "ghost")])
    assert replica.revision == 1 and replica.queue == [("a", "A")]
    assert replica.ingest([ev(2, ADD, "b", "B")])
    assert replica.revision == 2


def test_replica_refuses_gap_and_unorderable_input():
    replica = Replica()
    assert not replica.ingest([ev(2, ADD, "a")])
    assert not replica.ingest([ev(1, ADD, "a"), "junk"])
    assert replica.revision == 0 and replica.queue == []


def test_replica_ignores_already_seen_events():
    replica = Replica()
    replica.ingest([ev(1, ADD, "a", "A")])
    assert replica.ingest([ev(1, ADD, "a", "A")])
    assert replica.queue == [("a", "A")]


def test_open_store_quarantines_an_unreplayable_tail_and_keeps_the_prefix(tmp_path):
    path = tmp_path / "room.journal"
    journal = room_journal.RoomJournal(path)
    assert journal.append(ev(1, ADD, "a", "A"), "k1")
    assert journal.append(ev(2, ADD, "a", "A"), "k2")  # duplicate item, valid checksum
    opened = room_journal.open_store(path)  # #2817: keep prefix, quarantine tail, notify
    assert opened.queue == [("a", "A")] and opened.recovery_notice
    assert (tmp_path / "room.journal.tail-quarantine").exists()


def test_open_store_recovers_a_valid_journal(tmp_path):
    path = tmp_path / "room.journal"
    journal = room_journal.RoomJournal(path)
    assert journal.append(ev(1, ADD, "a", "A"), "k1")
    assert room_journal.open_store(path).queue == [("a", "A")]
