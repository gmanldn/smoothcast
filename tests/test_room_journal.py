"""Durable committed room journal: append, bounded recovery and commit boundaries (#1231)."""
from __future__ import annotations

import json
import os

import pytest

import room_journal
import room_store


def _events(count):
    return [room_store.Event(i + 1, room_store.ADD, f"item-{i}", f"Title {i}", -1)
            for i in range(count)]


def test_round_trip_recovers_the_committed_prefix(tmp_path):
    journal = room_journal.RoomJournal(tmp_path / "journal.log")
    events = _events(5)
    for event in events:
        assert journal.append(event, f"k{event.seq}")
    assert journal.recover() == events


def test_torn_tail_is_truncated_to_the_valid_prefix(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        journal.append(event, f"k{event.seq}")
    with open(path, "ab") as handle:
        handle.write(b'deadbeef {"seq":4,')          # a partial record, no newline
    assert journal.recover() == _events(3)
    assert path.read_bytes().endswith(b"\n")         # the torn tail was dropped


def test_crc_mismatch_stops_at_the_corrupt_record(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        journal.append(event, f"k{event.seq}")
    data = path.read_bytes()
    path.write_bytes(data[:-3] + bytes([data[-3] ^ 0x01]) + data[-2:])
    damaged = path.read_bytes()
    assert journal.recover() == _events(2)
    assert journal.recovery_error == "journal_record_corrupt"
    assert not journal.append(_events(3)[2], "k3")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_record_corrupt"):
        room_journal.open_store(path)
    assert path.read_bytes() == damaged


def test_unrecognised_header_is_quarantined(tmp_path):
    path = tmp_path / "journal.log"
    path.write_bytes(b"not a smoothcast journal\n")
    assert room_journal.RoomJournal(path).recover() == []
    assert not path.exists() and (tmp_path / "journal.log.corrupt").exists()


def test_newer_schema_is_refused_without_rewriting(tmp_path):
    path = tmp_path / "journal.log"
    original = b"# smoothcast room journal schema 2\n"
    path.write_bytes(original)
    assert room_journal.RoomJournal(path).recover() == []
    assert path.read_bytes() == original             # never rewritten or quarantined


def test_non_monotonic_sequence_stops_at_the_prefix(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    journal.append(_events(1)[0], "k1")
    gap = room_store.Event(3, room_store.ADD, "gap", "", -1)
    assert not journal.append(gap, "k3")  # normal writers cannot create a gap
    with path.open("ab") as handle:
        handle.write(room_journal.encode(gap, "k3"))  # inject invalid history
    before = path.read_bytes()
    assert journal.recover() == _events(1)
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_record_corrupt"):
        room_journal.open_store(path)
    assert path.read_bytes() == before


def test_oversized_record_is_rejected(tmp_path):
    journal = room_journal.RoomJournal(tmp_path / "journal.log")
    assert not journal.append(room_store.Event(1, room_store.ADD, "i", "x" * 9000, -1), "k1")
    assert not (tmp_path / "journal.log").exists()


def test_open_store_journals_and_recovers(tmp_path):
    path = tmp_path / "journal.log"
    store = room_journal.open_store(path)
    assert store.submit(room_store.Command(room_store.ADD, "k1", "a", "A")).ok
    assert store.submit(room_store.Command(room_store.ADD, "k2", "b", "B")).ok
    recovered = room_journal.open_store(path)
    assert recovered.revision == 2
    assert recovered.queue == [("a", "A"), ("b", "B")]


def test_journal_failure_blocks_the_commit():
    failing = type("J", (), {"append": staticmethod(lambda event, key: False)})()
    store = room_store.RoomStore(journal=failing)
    result = store.submit(room_store.Command(room_store.ADD, "k", "a", "A"))
    assert result == room_store.Result(False, "journal_unavailable")
    assert store.revision == 0 and store.queue == []


def test_recovered_store_dedupes_a_replayed_command(tmp_path):
    path = tmp_path / "journal.log"
    store = room_journal.open_store(path)
    assert store.submit(room_store.Command(room_store.ADD, "k1", "a", "A")).ok
    recovered = room_journal.open_store(path)
    replay = recovered.submit(room_store.Command(room_store.ADD, "k1", "a", "A"))
    assert replay.ok and replay.duplicate
    assert recovered.revision == 1
    assert recovered.queue == [("a", "A")]


def test_short_writes_are_completed_before_ack(tmp_path, monkeypatch):
    journal = room_journal.RoomJournal(tmp_path / "journal.log")
    original = room_journal.os.write
    monkeypatch.setattr(room_journal.os, "write",
                        lambda fd, data: original(fd, data[:7]))
    assert journal.append(_events(1)[0], "k1")
    assert journal.recover() == _events(1)


def test_failed_sync_rolls_back_without_poisoning_next_append(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second = _events(2)
    assert journal.append(first, "k1")
    before = path.read_bytes()
    sync = room_journal.os.fsync
    calls = 0

    def fail_once(fd):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("injected fsync failure")
        sync(fd)

    monkeypatch.setattr(room_journal.os, "fsync", fail_once)
    assert not journal.append(second, "k2")
    assert path.read_bytes() == before
    assert journal.append(second, "k2")
    assert journal.recover() == [first, second]


def test_uncertain_rollback_disables_writer(tmp_path, monkeypatch):
    journal = room_journal.RoomJournal(tmp_path / "journal.log")

    def fail(_fd):
        raise OSError("injected sync failure")

    with monkeypatch.context() as patch:
        patch.setattr(room_journal.os, "fsync", fail)
        assert not journal.append(_events(1)[0], "k1")
    assert not journal.append(_events(1)[0], "k1")


def test_recovery_record_limit_preserves_history_and_fences_writer(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        assert journal.append(event, f"k{event.seq}")
    before = path.read_bytes()
    monkeypatch.setattr(room_journal, "MAX_RECOVERY_RECORDS", 2)
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_record_limit"):
        room_journal.open_store(path)
    assert path.read_bytes() == before


def test_oversized_journal_is_not_truncated_or_appended(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert journal.append(_events(1)[0], "k1")
    before = path.read_bytes()
    monkeypatch.setattr(room_journal, "MAX_JOURNAL_BYTES", len(before) - 1)
    assert journal.recover() == []
    assert not journal.append(_events(2)[1], "k2")
    assert path.read_bytes() == before


def test_failed_tail_repair_fences_writer(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert journal.append(_events(1)[0], "k1")
    with path.open("ab") as handle:
        handle.write(b"torn")

    def fail(_fd):
        raise OSError("injected repair sync failure")

    with monkeypatch.context() as patch:
        patch.setattr(room_journal.os, "fsync", fail)
        assert journal.recover() == _events(1)
    assert not journal.append(_events(2)[1], "k2")


def test_open_store_distinguishes_missing_from_unreadable_journal(tmp_path):
    missing = tmp_path / "missing.log"
    assert room_journal.open_store(missing).revision == 0
    directory = tmp_path / "directory"
    directory.mkdir()
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_read_failed"):
        room_journal.open_store(directory)


def test_open_store_refuses_newer_schema_without_modifying_it(tmp_path):
    path = tmp_path / "journal.log"
    original = b"# smoothcast room journal schema 2\n"
    path.write_bytes(original)
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_schema_unsupported"):
        room_journal.open_store(path)
    assert path.read_bytes() == original


def test_open_store_refuses_failed_tail_repair(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert journal.append(_events(1)[0], "k1")
    with path.open("ab") as handle:
        handle.write(b"torn")

    def fail(_fd):
        raise OSError("injected repair sync failure")

    monkeypatch.setattr(room_journal.os, "fsync", fail)
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_repair_failed"):
        room_journal.open_store(path)


def test_quarantine_fences_new_instances_and_prevents_empty_bootstrap(tmp_path):
    path = tmp_path / "journal.log"
    original = b"not a smoothcast journal\n"
    path.write_bytes(original)
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_header_invalid"):
        room_journal.open_store(path)
    quarantine = path.with_name(path.name + ".corrupt")
    assert quarantine.read_bytes() == original
    assert not path.exists()
    for _ in range(2):
        with pytest.raises(room_journal.JournalRecoveryError, match="journal_quarantined"):
            room_journal.open_store(path)
        assert not room_journal.RoomJournal(path).append(_events(1)[0], "k1")
    assert not path.exists()
    assert quarantine.read_bytes() == original


def test_quarantine_fences_existing_live_path_without_overwriting_evidence(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert journal.append(_events(1)[0], "k1")
    before = path.read_bytes()
    quarantine = path.with_name(path.name + ".corrupt")
    quarantine.write_bytes(b"previous evidence")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_quarantined"):
        room_journal.open_store(path)
    assert not journal.append(_events(2)[1], "k2")
    assert path.read_bytes() == before
    assert quarantine.read_bytes() == b"previous evidence"


def test_first_append_requires_directory_publication(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    calls = []

    def fail():
        calls.append("parent")
        raise OSError("injected directory sync failure")

    with monkeypatch.context() as patch:
        patch.setattr(journal, "_sync_parent", fail)
        assert not journal.append(_events(1)[0], "k1")
    assert calls == ["parent"]
    assert path.read_bytes() == b""
    assert journal.append(_events(1)[0], "k1")
    assert journal.recover() == _events(1)


def test_each_acknowledgement_syncs_watermark_directory(tmp_path, monkeypatch):
    journal = room_journal.RoomJournal(tmp_path / "journal.log")
    calls = []
    monkeypatch.setattr(journal, "_sync_parent", lambda: calls.append("parent"))
    for event in _events(3):
        assert journal.append(event, f"k{event.seq}")
    assert calls == ["parent"] * 4  # initial journal + three watermark publications


def test_quarantine_syncs_parent(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    path.write_bytes(b"bad header")
    journal = room_journal.RoomJournal(path)
    calls = []
    monkeypatch.setattr(journal, "_sync_parent", lambda: calls.append("parent"))
    assert journal.recover() == []
    assert calls == ["parent"]
    assert path.with_name("journal.log.corrupt").exists()


def test_corrupt_middle_record_preserves_all_following_bytes(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        assert journal.append(event, f"k{event.seq}")
    damaged = path.read_bytes().replace(b"Title 1", b"Title X", 1)
    path.write_bytes(damaged)
    assert journal.recover() == _events(1)
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_record_corrupt"):
        room_journal.open_store(path)
    assert path.read_bytes() == damaged


def test_oversized_tail_is_not_mistaken_for_torn_eof(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert journal.append(_events(1)[0], "k1")
    with path.open("ab") as handle:
        handle.write(b"x" * (room_journal.MAX_RECORD_BYTES + 1))
    before = path.read_bytes()
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_record_oversized"):
        room_journal.open_store(path)
    assert path.read_bytes() == before


def test_stale_recovered_store_cannot_append_duplicate_sequence(tmp_path):
    path = tmp_path / "journal.log"
    first = room_journal.open_store(path)
    second = room_journal.open_store(path)
    assert first.submit(room_store.Command(room_store.ADD, "k1", "a", "A")).ok
    before = path.read_bytes()
    rejected = second.submit(room_store.Command(room_store.ADD, "k2", "b", "B"))
    assert not rejected.ok and rejected.reason == "journal_unavailable"
    assert second.revision == 0
    assert path.read_bytes() == before
    current = room_journal.open_store(path)
    assert current.submit(room_store.Command(room_store.ADD, "k2", "b", "B")).ok
    assert room_journal.open_store(path).queue == [("a", "A"), ("b", "B")]


def test_concurrent_journal_instances_only_one_sequence_wins(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / "journal.log"
    barrier = Barrier(2)

    def attempt(item):
        journal = room_journal.RoomJournal(path)
        barrier.wait(timeout=3)
        return journal.append(room_store.Event(1, room_store.ADD, item), item)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(attempt, ("a", "b")))
    assert int(first) + int(second) == 1
    assert room_journal.open_store(path).revision == 1


def test_append_refuses_incomplete_tail_before_recovery(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second = _events(2)
    assert journal.append(first, "k1")
    with path.open("ab") as handle:
        handle.write(b"torn")
    before = path.read_bytes()
    assert not room_journal.RoomJournal(path).append(second, "k2")
    assert path.read_bytes() == before
    assert journal.recover() == [first]
    assert journal.append(second, "k2")


@pytest.mark.parametrize("dangling", [False, True])
def test_symlink_journal_is_never_followed(tmp_path, dangling):
    path = tmp_path / "journal.log"
    target = tmp_path / "unrelated.log"
    if not dangling:
        target.write_bytes(b"unrelated private data")
    try:
        path.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable")
    journal = room_journal.RoomJournal(path)
    assert not journal.append(_events(1)[0], "k1")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_read_failed"):
        room_journal.open_store(path)
    assert path.is_symlink()
    if dangling:
        assert not target.exists()
    else:
        assert target.read_bytes() == b"unrelated private data"


def test_hardlinked_journal_is_refused(tmp_path):
    import os

    target = tmp_path / "original.log"
    journal = room_journal.RoomJournal(target)
    assert journal.append(_events(1)[0], "k1")
    path = tmp_path / "alias.log"
    try:
        os.link(target, path)
    except (OSError, NotImplementedError):
        pytest.skip("hardlink creation unavailable")
    before = target.read_bytes()
    assert not room_journal.RoomJournal(path).append(_events(2)[1], "k2")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_read_failed"):
        room_journal.open_store(path)
    assert target.read_bytes() == before


def test_fifo_is_refused_without_opening(tmp_path):
    import os

    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO unavailable")
    path = tmp_path / "journal.log"
    os.mkfifo(path)
    assert not room_journal.RoomJournal(path).append(_events(1)[0], "k1")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_read_failed"):
        room_journal.open_store(path)


# ---- durable commit mark: torn acknowledged data vs uncommitted tail (#1231) -------------


def _mark(path):
    return path.with_name(path.name + room_journal.COMMIT_SUFFIX)


def test_commit_mark_records_each_acknowledged_append_and_persists(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        assert journal.append(event, f"k{event.seq}")
    recorded = json.loads(_mark(path).read_text(encoding="utf-8"))
    assert recorded == {"schema": room_journal.COMMIT_SCHEMA, "seq": 3,
                        "offset": path.stat().st_size}
    assert room_journal.RoomJournal(path).recover() == _events(3)   # survives a new instance
    if os.name != "nt":
        assert _mark(path).stat().st_mode & 0o777 == 0o600


def test_failed_append_records_no_commit_mark(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert not journal.append(room_store.Event(1, room_store.ADD, "i", "x" * 9000, -1), "k1")
    assert not _mark(path).exists()


def test_uncommitted_tail_beyond_the_mark_is_still_repaired(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        journal.append(event, f"k{event.seq}")
    with open(path, "ab") as handle:
        handle.write(b'deadbeef {"seq":4,')          # never acknowledged: never durable
    assert journal.recover() == _events(3)
    assert journal.recovery_error is None
    assert path.read_bytes().endswith(b"\n")


def test_torn_acknowledged_tail_fails_closed_instead_of_truncating(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        assert journal.append(event, f"k{event.seq}")
    acknowledged = path.read_bytes()
    path.write_bytes(acknowledged[:-1])              # the acked record lost its newline
    before = path.read_bytes()
    assert journal.recover() == _events(2)
    assert journal.recovery_error == "journal_commit_regression"
    assert not journal.append(_events(3)[2], "k3")   # writer fenced
    assert path.read_bytes() == before               # acknowledged bytes never dropped
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_regression"):
        room_journal.open_store(path)


def test_missing_journal_with_a_commit_mark_fails_closed(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert journal.append(_events(1)[0], "k1")
    path.unlink()                                    # acknowledged history is gone
    fresh = room_journal.RoomJournal(path)
    assert fresh.recover() == []
    assert fresh.recovery_error == "journal_commit_regression"
    assert not fresh.append(_events(1)[0], "k1")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_regression"):
        room_journal.open_store(path)


@pytest.mark.parametrize("damage", ["garbage", "symlink", "directory"])
def test_unverifiable_commit_mark_cannot_authorise_a_repair(tmp_path, damage):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        journal.append(event, f"k{event.seq}")
    mark = _mark(path)
    mark.unlink()
    if damage == "garbage":
        mark.write_bytes(b"{not json")
    elif damage == "directory":
        mark.mkdir()
    else:
        elsewhere = tmp_path / "elsewhere.json"
        elsewhere.write_text('{"schema":1,"seq":3,"offset":1}', encoding="utf-8")
        try:
            mark.symlink_to(elsewhere)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable")
    with open(path, "ab") as handle:
        handle.write(b'deadbeef {"seq":4,')
    before = path.read_bytes()
    assert journal.recover() == _events(3)
    assert journal.recovery_error == "journal_commit_unreadable"
    assert not journal.append(_events(4)[3], "k4")
    assert path.read_bytes() == before


def test_absent_commit_mark_keeps_the_previous_repair_behaviour(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    for event in _events(3):
        journal.append(event, f"k{event.seq}")
    _mark(path).unlink()                             # a legacy journal with no mark
    with open(path, "ab") as handle:
        handle.write(b'deadbeef {"seq":4,')
    assert journal.recover() == _events(3)
    assert journal.recovery_error is None
    assert path.read_bytes().endswith(b"\n")


def test_whole_acknowledged_record_loss_fences_clean_recovery_and_append(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second = _events(2)
    assert journal.append(first, "k1")
    prefix = path.read_bytes()
    assert journal.append(second, "k2")
    mark = _mark(path).read_bytes()
    path.write_bytes(prefix)

    # A new writer without recovery must not overwrite the higher watermark.
    fresh = room_journal.RoomJournal(path)
    assert not fresh.append(second, "k2")
    assert fresh.recovery_error == "journal_commit_regression"
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_regression"):
        room_journal.open_store(path)
    assert path.read_bytes() == prefix
    assert _mark(path).read_bytes() == mark


def test_append_cannot_recreate_missing_acknowledged_journal(tmp_path):
    path = tmp_path / "journal.log"
    first = _events(1)[0]
    assert room_journal.RoomJournal(path).append(first, "k1")
    mark = _mark(path).read_bytes()
    path.unlink()
    fresh = room_journal.RoomJournal(path)
    assert not fresh.append(first, "k1")
    assert fresh.recovery_error == "journal_commit_regression"
    assert not path.exists()
    assert _mark(path).read_bytes() == mark


def test_clean_journal_with_unreadable_mark_fails_closed(tmp_path):
    path = tmp_path / "journal.log"
    first, second = _events(2)
    assert room_journal.RoomJournal(path).append(first, "k1")
    before = path.read_bytes()
    _mark(path).write_bytes(b"invalid")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_unreadable"):
        room_journal.open_store(path)
    assert not room_journal.RoomJournal(path).append(second, "k2")
    assert path.read_bytes() == before
    assert _mark(path).read_bytes() == b"invalid"


def test_mark_must_point_to_exact_record_boundary(tmp_path):
    path = tmp_path / "journal.log"
    first, second, third = _events(3)
    journal = room_journal.RoomJournal(path)
    assert journal.append(first, "k1")
    mark = json.loads(_mark(path).read_text())
    assert journal.append(second, "k2")
    before = path.read_bytes()
    mark["offset"] -= 1
    _mark(path).write_text(json.dumps(mark))
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_regression"):
        room_journal.open_store(path)
    assert not room_journal.RoomJournal(path).append(third, "k3")
    assert path.read_bytes() == before


def test_older_valid_mark_allows_complete_newer_prefix(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second, third = _events(3)
    assert journal.append(first, "k1")
    older = _mark(path).read_bytes()
    assert journal.append(second, "k2")
    _mark(path).write_bytes(older)
    assert room_journal.open_store(path).revision == 2
    assert room_journal.RoomJournal(path).append(third, "k3")
    assert room_journal.RoomJournal(path).recover() == [first, second, third]


def test_record_limit_last_commit_is_recoverable(tmp_path, monkeypatch):
    monkeypatch.setattr(room_journal, "MAX_RECOVERY_RECORDS", 2)
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second, third = _events(3)
    assert journal.append(first, "k1")
    assert journal.append(second, "k2")
    assert not journal.append(third, "k3")
    assert room_journal.open_store(path).revision == 2


@pytest.mark.parametrize("stage", ["replace", "directory"])
def test_watermark_failure_never_acknowledges_and_preserves_record(tmp_path, monkeypatch, stage):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second = _events(2)
    assert journal.append(first, "k1")
    previous_mark = _mark(path).read_bytes()

    def fail(*args):
        raise OSError("injected watermark publication failure")

    with monkeypatch.context() as patch:
        if stage == "replace":
            patch.setattr(room_journal.os, "replace", fail)
        else:
            patch.setattr(journal, "_sync_parent", fail)
        assert not journal.append(second, "k2")
        assert journal.recovery_error == "journal_commit_uncertain"
        assert not journal.append(second, "k2")
    assert not list(tmp_path.glob(".*.tmp"))
    if stage == "replace":
        assert _mark(path).read_bytes() == previous_mark
    assert path.read_bytes().endswith(room_journal.encode(second, "k2"))

    # A fresh recovery publishes a durable mark before exposing the receipt.
    recovered = room_journal.open_store(path)
    assert recovered.revision == 2
    assert recovered.submit(room_store.Command(room_store.ADD, "k2", second.item)).ok
    mark = json.loads(_mark(path).read_text())
    assert mark["seq"] == 2 and mark["offset"] == path.stat().st_size


def test_uncertain_commit_has_distinct_store_result(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    store = room_journal.open_store(path)
    assert store.submit(room_store.Command(room_store.ADD, "k1", "one")).ok

    def fail(*args):
        raise OSError("injected publication failure")

    monkeypatch.setattr(store.journal, "_write_commit", fail)
    result = store.submit(room_store.Command(room_store.ADD, "k2", "two"))
    assert not result.ok and result.reason == "journal_uncertain"
    assert store.revision == 1
    assert not store.submit(room_store.Command(room_store.ADD, "k3", "three")).ok


def test_recovery_does_not_expose_receipts_when_watermark_publication_fails(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    assert journal.append(_events(1)[0], "k1")
    before = path.read_bytes()

    def fail(*args):
        raise OSError("injected recovery publication failure")

    monkeypatch.setattr(room_journal.RoomJournal, "_write_commit", fail)
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_uncertain"):
        room_journal.open_store(path)
    assert path.read_bytes() == before


def test_failed_append_and_failed_rollback_report_uncertain(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    store = room_journal.open_store(path)
    assert store.submit(room_store.Command(room_store.ADD, "k1", "one")).ok

    def fail(_fd):
        raise OSError("injected fsync failure")

    with monkeypatch.context() as patch:
        patch.setattr(room_journal.os, "fsync", fail)
        result = store.submit(room_store.Command(room_store.ADD, "k2", "two"))
        assert not result.ok and result.reason == "journal_uncertain"
    assert store.revision == 1
    assert not store.submit(room_store.Command(room_store.ADD, "k3", "three")).ok


def test_replaced_commit_mark_cannot_authorise_append(tmp_path, monkeypatch):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second = _events(2)
    assert journal.append(first, "k1")
    mark = _mark(path)
    original = mark.read_bytes()
    before = path.read_bytes()
    replacement = tmp_path / "replacement"
    replacement.write_bytes(original)
    open_fd = room_journal.os.open

    def swap(name, flags, *args, **kwargs):
        if name == mark:
            os.replace(replacement, mark)
        return open_fd(name, flags, *args, **kwargs)

    monkeypatch.setattr(room_journal.os, "open", swap)
    fresh = room_journal.RoomJournal(path)
    assert not fresh.append(second, "k2")
    assert fresh.recovery_error == "journal_commit_unreadable"
    assert path.read_bytes() == before
    assert mark.read_bytes() == original


def test_commit_mark_hardlink_is_refused_without_mutation(tmp_path):
    path = tmp_path / "journal.log"
    journal = room_journal.RoomJournal(path)
    first, second = _events(2)
    assert journal.append(first, "k1")
    mark = _mark(path)
    alias = tmp_path / "alias"
    try:
        os.link(mark, alias)
    except (OSError, NotImplementedError):
        pytest.skip("hardlink creation unavailable")
    before, watermark = path.read_bytes(), mark.read_bytes()
    assert not room_journal.RoomJournal(path).append(second, "k2")
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_unreadable"):
        room_journal.open_store(path)
    assert path.read_bytes() == before
    assert mark.read_bytes() == alias.read_bytes() == watermark


def _raw_record(fields):
    import zlib
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return b"%08x %s\n" % (zlib.crc32(payload), payload)


def _seed(path, count):
    journal = room_journal.RoomJournal(path)
    for event in _events(count):
        assert journal.append(event, f"k{event.seq}")
    return path.read_bytes()


@pytest.mark.parametrize("fields", [
    {"seq": 2, "kind": "bogus", "item": "x", "title": "", "index": -1, "key": "k2"},
    {"seq": 2, "kind": "add", "item": "", "title": "", "index": -1, "key": "k2"},
    {"seq": 2, "kind": "remove", "item": "", "title": "", "index": -1, "key": "k2"},
    {"seq": 2, "kind": "add", "item": "z", "title": "", "index": -1, "key": "k1"},  # reused key
])
def test_checksummed_but_uncommittable_record_fails_closed(tmp_path, fields):
    path = tmp_path / "journal.log"
    raw = _seed(path, 1)
    path.write_bytes(raw + _raw_record(fields))
    journal = room_journal.RoomJournal(path)
    assert journal.recover() == _events(1)
    assert journal.recovery_error == "journal_record_corrupt"
    assert path.read_bytes() == raw + _raw_record(fields)  # evidence preserved
    assert not journal.append(room_store.Event(2, room_store.ADD, "n", "", -1), "n")


def test_clear_record_needs_no_item(tmp_path):
    path = tmp_path / "journal.log"
    raw = _seed(path, 1)
    path.write_bytes(raw + _raw_record(
        {"seq": 2, "kind": "clear", "item": "", "title": "", "index": -1, "key": "c"}))
    assert len(room_journal.RoomJournal(path).recover()) == 2


def test_every_truncation_recovers_a_prefix_and_is_idempotent(tmp_path):
    raw = _seed(tmp_path / "src.log", 4)
    path = tmp_path / "truncated.log"
    commit = path.with_name(path.name + ".commit")
    corrupt = path.with_name(path.name + ".corrupt")
    for cut in range(len(raw) + 1):
        # Reuse one path: every case has fresh bytes and no commit marker, but
        # avoids creating a journal and lock sidecar for every possible cut.
        commit.unlink(missing_ok=True)
        corrupt.unlink(missing_ok=True)
        path.write_bytes(raw[:cut])
        first = room_journal.RoomJournal(path).recover()
        assert first == _events(4)[:len(first)]
        assert not path.with_name(path.name + ".corrupt").exists()
        assert room_journal.RoomJournal(path).recover() == first  # repair is idempotent
        if cut:
            assert path.read_bytes() == raw[:len(path.read_bytes())]


def test_every_single_byte_flip_never_yields_altered_history(tmp_path):
    raw = _seed(tmp_path / "src.log", 4)
    mark = (tmp_path / "src.log.commit").read_bytes()
    for pos in range(len(raw)):
        path = tmp_path / f"f{pos}.log"
        flipped = bytearray(raw)
        flipped[pos] ^= 0x01
        path.write_bytes(bytes(flipped))
        path.with_name(path.name + ".commit").write_bytes(mark)
        recovered = room_journal.RoomJournal(path).recover()
        assert recovered == _events(4)[:len(recovered)]
        assert len(recovered) < 4 or bytes(flipped) == raw


def test_open_store_replay_is_idempotent(tmp_path):
    path = tmp_path / "journal.log"
    _seed(path, 3)
    one = room_journal.open_store(path)
    two = room_journal.open_store(path)
    assert one.queue == two.queue and one.revision == two.revision == 3


def test_torn_header_of_first_append_is_repaired_not_quarantined(tmp_path):
    path = tmp_path / "journal.log"
    path.write_bytes(room_journal._HEADER[:10])
    journal = room_journal.RoomJournal(path)
    assert journal.recover() == []
    assert journal.recovery_error is None
    assert path.read_bytes() == b""
    assert not path.with_name("journal.log.corrupt").exists()
    assert journal.append(_events(1)[0], "k1")


def test_torn_header_with_commit_mark_fails_closed(tmp_path):
    path = tmp_path / "journal.log"
    _seed(path, 1)
    path.write_bytes(room_journal._HEADER[:10])
    journal = room_journal.RoomJournal(path)
    assert journal.recover() == []
    assert journal.recovery_error is not None


def _journal_with_duplicate_add(path):
    journal = room_journal.RoomJournal(path)
    events = [room_store.Event(1, room_store.ADD, "a", "A", -1),
              room_store.Event(2, room_store.ADD, "b", "B", -1),
              room_store.Event(3, room_store.ADD, "a", "A again", -1),
              room_store.Event(4, room_store.ADD, "c", "C", -1)]
    for event in events:
        assert journal.append(event, f"k{event.seq}")
    return events


def test_unreplayable_tail_is_quarantined_and_prefix_kept(tmp_path):
    path = tmp_path / "journal.log"
    _journal_with_duplicate_add(path)
    original = path.read_bytes()
    opened = room_journal.open_store(path)
    assert [e.seq for e in opened.events] == [1, 2]
    assert opened.recovery_notice and "2 unreadable" in opened.recovery_notice
    assert (tmp_path / "journal.log.tail-quarantine").read_bytes() == original
    # the repaired journal accepts new commits and survives restart
    assert opened.submit(room_store.Command(room_store.ADD, "k9", "z", "Z")).ok
    assert [e.seq for e in room_journal.open_store(path).events] == [1, 2, 3]


def test_repeated_starts_do_not_requarantine(tmp_path):
    path = tmp_path / "journal.log"
    _journal_with_duplicate_add(path)
    room_journal.open_store(path)
    repaired = path.read_bytes()
    for _ in range(3):
        again = room_journal.open_store(path)
        assert again.recovery_notice is None and again.revision == 2
    assert path.read_bytes() == repaired
    assert [p.name for p in tmp_path.glob("*.tail-quarantine*")
            if not p.name.startswith("journal.log.commit")] == ["journal.log.tail-quarantine"]


@pytest.mark.parametrize("duplicate", ["seq_low", "seq_high", "offset", "schema"])
def test_duplicate_commit_mark_fields_cannot_authorise_repair(tmp_path, duplicate):
    path = tmp_path / "journal.log"
    first, second = _events(2)
    journal = room_journal.RoomJournal(path)
    assert journal.append(first, "k1")
    offset = path.stat().st_size
    # A duplicate field must be refused even when its last value describes
    # an otherwise valid prefix. No repair, new receipt or watermark rewrite.
    fields = {
        "seq_low": f'"schema":1,"seq":2,"seq":1,"offset":{offset}',
        "seq_high": f'"schema":1,"seq":0,"seq":1,"offset":{offset}',
        "offset": f'"schema":1,"seq":1,"offset":1,"offset":{offset}',
        "schema": f'"schema":1,"schema":1,"seq":1,"offset":{offset}',
    }
    ambiguous = ("{" + fields[duplicate] + "}").encode()
    _mark(path).write_bytes(ambiguous)
    with path.open("ab") as handle:
        handle.write(b"torn")
    before = path.read_bytes()
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_commit_unreadable"):
        room_journal.open_store(path)
    assert not room_journal.RoomJournal(path).append(second, "k2")
    assert path.read_bytes() == before
    assert _mark(path).read_bytes() == ambiguous


@pytest.mark.parametrize("field", [b'"kind":"remove",', b'"key":"k1",'])
def test_duplicate_checksummed_event_fields_preserve_corrupt_history(tmp_path, field):
    import zlib

    path = tmp_path / "journal.log"
    prefix = _seed(path, 1)
    watermark = _mark(path).read_bytes()
    payload = (b'{"seq":2,' + field
               + b'"kind":"add","item":"new","title":"New","index":-1,"key":"k2"}')
    before = prefix + b"%08x %s\n" % (zlib.crc32(payload), payload)
    path.write_bytes(before)
    journal = room_journal.RoomJournal(path)
    assert journal.recover() == _events(1)
    assert journal.recovery_error == "journal_record_corrupt"
    with pytest.raises(room_journal.JournalRecoveryError, match="journal_record_corrupt"):
        room_journal.open_store(path)
    assert not journal.append(_events(2)[1], "k2")
    assert path.read_bytes() == before
    assert _mark(path).read_bytes() == watermark


@pytest.mark.parametrize("restart", [False, True])
def test_durable_receipt_survives_retry_cache_eviction(tmp_path, monkeypatch, restart):
    monkeypatch.setattr(room_store, "MAX_SEEN_KEYS", 2)
    path = tmp_path / "journal.log"
    room = room_journal.open_store(path)
    command = room_store.Command(room_store.CLEAR, "first")
    first = room.submit(command)
    assert first.ok
    for i in range(4):
        assert room.submit(room_store.Command(room_store.ADD, f"add-{i}", f"item-{i}")).ok
        assert not room.submit(room_store.Command(room_store.REMOVE, f"bad-{i}", "missing")).ok
    if restart:
        room = room_journal.open_store(path)
    before = path.read_bytes()
    snapshot = room.snapshot()
    result = room.submit(command)
    assert result.ok and result.duplicate and result.event == first.event
    assert room.snapshot() == snapshot and path.read_bytes() == before
    assert room_journal.open_store(path).snapshot() == snapshot
