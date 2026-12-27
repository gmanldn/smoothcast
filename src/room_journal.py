"""Durable committed room journal (MESH2-04, #1231 first slice).

The authoritative room store's committed event prefix persists as an
append-only, checksummed, schema-versioned log. Recovery reads the longest
valid prefix and repairs a bounded incomplete EOF tail. Complete corrupt
records are preserved for explicit recovery, never silently discarded.
A sidecar durable commit mark records the highest acknowledged commit, so a
torn *acknowledged* record fails closed instead of being repaired away as an
uncommitted tail. Pure and GTK-free.

Group commit (#9375): ``stage`` writes a record and returns a ticket; ``wait``
returns once an fsync and commit mark cover it, so edits arriving within
``GROUP_WINDOW`` share them. Nothing may be acknowledged before ``wait``. The
file lock is held while any record is pending. A failed commit drops every
pending record and refuses new ones until the owner of the in-memory state
calls ``rolled_back``. ``append`` is the one-record form of both steps.
"""
from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
import zlib
from pathlib import Path

import room_checkpoint
import room_store
import store

SCHEMA = 1
MAX_RECORD_BYTES = 4096
MAX_RECOVERY_RECORDS = 100_000
MAX_JOURNAL_BYTES = 64 * 1024 * 1024
JOURNAL_NAME = "room-journal.log"
COMMIT_SUFFIX = ".commit"
COMMIT_SCHEMA = 1
MAX_COMMIT_BYTES = 256
GROUP_WINDOW = 0.002  # seconds a commit waits for other edits to join it (#9375)
_FIELDS = ("seq", "kind", "item", "title", "index", "key")
_KINDS = frozenset((room_store.ADD, room_store.REMOVE, room_store.MOVE, room_store.CLEAR))
_HEADER = b"# smoothcast room journal schema 1\n"
_HEADER_RE = re.compile(rb"# smoothcast room journal schema (\d+)\n")


def encode(event: room_store.Event, key: str) -> bytes:
    """One checksummed JSON line for a committed event and its idempotency key."""
    fields = {name: getattr(event, name) for name in _FIELDS if name != "key"}
    fields["key"] = key
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return b"%08x %s\n" % (zlib.crc32(payload), payload)


def _unique_object(pairs):
    """A valid checksum must not legitimise ambiguous JSON fields."""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate journal JSON key")
    return obj


# Reused: building a decoder per line was a fifth of a 10,000-record recovery.
_JSON = json.JSONDecoder(object_pairs_hook=_unique_object)


def _decode(line: bytes) -> tuple[room_store.Event, str] | None:
    if not line or len(line) > MAX_RECORD_BYTES:
        return None
    crc_hex, _, payload = line.partition(b" ")
    if not payload:
        return None
    try:
        crc = int(crc_hex, 16)
    except ValueError:
        return None
    if zlib.crc32(payload) != crc:
        return None
    try:
        fields = _JSON.decode(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, dict) or set(fields) != set(_FIELDS):
        return None
    if not (type(fields["seq"]) is int and type(fields["kind"]) is str
            and type(fields["item"]) is str and type(fields["title"]) is str
            and type(fields["index"]) is int and type(fields["key"]) is str):
        return None
    kind = fields["kind"]
    if kind not in _KINDS or (kind != room_store.CLEAR and not fields["item"]):
        return None  # a checksummed record the store could never have committed
    event = room_store.Event(fields["seq"], fields["kind"], fields["item"],
                             fields["title"], fields["index"])
    return event, fields["key"]


class JournalRecoveryError(RuntimeError):
    """Recovery could not establish a usable local journal."""


class _CommitMarkUnreadable(Exception):
    """The durable commit mark exists but cannot be trusted."""


class RoomJournal:
    """Append-only committed-event log with bounded recovery."""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._file_lock = store.Store(self.path)
        self._write_uncertain = False
        self.recovery_error: str | None = None
        self.commits = 0  # successful group commits, for the benchmark
        # Group commit state, guarded by _lock. _fd is open exactly while records
        # are pending, and then the advisory file lock is held too.
        self._cond = threading.Condition(self._lock)
        self._fd: int | None = None
        self._held = None
        self._new_file = False
        self._syncing = False
        self._staged = self._durable = 0          # tickets
        self._end = self._durable_end = 0         # byte offsets
        self._end_seq = self._durable_seq = 0     # record sequence numbers
        self._failures: list[tuple[int, int, str]] = []
        self.rollback_seq: int | None = None      # set by a failed commit

    def _quarantined(self) -> bool:
        # The quarantined original is a persistent recovery fence, including
        # across process restarts. A missing live path is not proof of bootstrap.
        try:
            self.path.with_name(self.path.name + ".corrupt").lstat()
        except FileNotFoundError:
            return False
        return True

    def _commit_path(self) -> Path:
        return self.path.with_name(self.path.name + COMMIT_SUFFIX)

    def _write_commit(self, seq: int, offset: int) -> None:
        """Publish the watermark after the journal fsync, or propagate failure.

        A successful acknowledgement requires both the mark contents and its
        directory entry to be durable. Never truncate a journal after a failed
        publication: replacement may already have succeeded.
        """
        payload = json.dumps({"schema": COMMIT_SCHEMA, "seq": seq, "offset": offset},
                             sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(payload) > MAX_COMMIT_BYTES:
            raise OSError("commit mark exceeds limit")
        store.replace_bytes(self._commit_path(), payload, durable=True)
        self._sync_parent()

    def _read_commit(self) -> tuple[int, int] | None:
        """``(seq, offset)`` of the durable commit mark; ``None`` when absent.

        Raises ``_CommitMarkUnreadable`` when a mark exists but is not an
        ordinary owner-only file with the expected bounded schema, so an
        unverifiable mark can never authorise discarding history.
        """
        target = self._commit_path()
        try:
            before = target.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise _CommitMarkUnreadable("commit mark cannot be inspected") from exc
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise _CommitMarkUnreadable("commit mark is not an ordinary private file")
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(target, flags | getattr(os, "O_BINARY", 0))
            try:
                actual = os.fstat(fd)
                after = target.lstat()
                if (not stat.S_ISREG(actual.st_mode) or not stat.S_ISREG(after.st_mode)
                        or actual.st_nlink != 1 or after.st_nlink != 1
                        or not os.path.samestat(before, actual)
                        or not os.path.samestat(actual, after)):
                    raise _CommitMarkUnreadable("commit mark identity changed or has aliases")
                raw = os.read(fd, MAX_COMMIT_BYTES + 1)
            finally:
                os.close(fd)
        except OSError as exc:
            raise _CommitMarkUnreadable("commit mark is unreadable") from exc
        if len(raw) > MAX_COMMIT_BYTES:
            raise _CommitMarkUnreadable("commit mark is oversized")
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        except (ValueError, RecursionError) as exc:
            raise _CommitMarkUnreadable("commit mark is not valid JSON") from exc
        if (not isinstance(value, dict) or set(value) != {"schema", "seq", "offset"}
                or type(value["schema"]) is not int or value["schema"] != COMMIT_SCHEMA
                or type(value["seq"]) is not int or type(value["offset"]) is not int
                or not 0 < value["seq"] <= MAX_RECOVERY_RECORDS or value["offset"] < 0):
            raise _CommitMarkUnreadable("commit mark has an unsupported shape")
        return value["seq"], value["offset"]

    def _repair_would_lose_a_commit(self, records, consumed: int, size: int,
                                    fd: int | None = None) -> bool:
        """Reject a prefix below the durable mark, even at a clean EOF.

        Where a file is present, verify the marked record boundary with a
        bounded tail read. Restore the descriptor position because recovery
        owns a buffered file object.
        """
        try:
            mark = self._read_commit()
        except _CommitMarkUnreadable:
            self.recovery_error = "journal_commit_unreadable"
            return True
        if mark is None:
            return False
        seq, offset = mark
        if offset > size or seq > len(records) or consumed < offset:
            self.recovery_error = "journal_commit_regression"
            return True
        if fd is not None and not self._mark_matches_file(fd, consumed, mark):
            self.recovery_error = "journal_commit_regression"
            return True
        return False

    def _mark_matches_file(self, fd: int, size: int, mark: tuple[int, int]) -> bool:
        seq, offset = mark
        if not len(_HEADER) < offset <= size:
            return False
        position = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            return self._next_sequence(fd, offset) == seq + 1
        finally:
            os.lseek(fd, position, os.SEEK_SET)

    def _open_regular(self, flags: int) -> int:
        """Reject aliases and special files, including on platforms without O_NOFOLLOW."""
        try:
            before = self.path.lstat()
        except FileNotFoundError:
            before = None
        if before is not None and not stat.S_ISREG(before.st_mode):
            raise OSError("journal is not a regular file")
        fd = os.open(self.path, flags | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            actual = os.fstat(fd)
            after = self.path.lstat()
            if (not stat.S_ISREG(actual.st_mode) or not stat.S_ISREG(after.st_mode)
                    or not os.path.samestat(actual, after)
                    or (before is not None and not os.path.samestat(before, actual))
                    or actual.st_nlink != 1):
                raise OSError("journal file identity changed or has aliases")
            return fd
        except BaseException:  # noqa: BLE001 - always close the candidate fd, then re-raise
            os.close(fd)
            raise

    def _sync_parent(self) -> None:
        # POSIX file fsync alone does not persist a newly created directory
        # entry. Windows directory durability needs native qualification.
        if os.name == "nt":
            return
        fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _next_sequence(self, fd: int, size: int) -> int | None:
        """Read only the bounded last record while holding the file lock."""
        if not size or size == len(_HEADER):
            return 1
        start = max(len(_HEADER), size - MAX_RECORD_BYTES - 1)
        os.lseek(fd, start, os.SEEK_SET)
        tail = os.read(fd, size - start)
        if len(tail) != size - start or not tail.endswith(b"\n"):
            return None
        _before, sep, last = tail[:-1].rpartition(b"\n")
        if not sep and start != len(_HEADER):
            return None  # could be a partial or oversized record
        if len(last) + 1 > MAX_RECORD_BYTES:
            return None
        parsed = _decode(last)
        if parsed is None or not 1 <= parsed[0].seq <= MAX_RECOVERY_RECORDS:
            return None
        return parsed[0].seq + 1

    def append(self, event: room_store.Event, key: str) -> bool:
        """Durably append one committed event and its idempotency key; False on failure."""
        ticket = self.stage(event, key)
        if ticket is None:
            return False
        if self.wait(ticket):
            self.rolled_back()  # this caller holds no state ahead of the journal
            return False
        return True

    def stage(self, event: room_store.Event, key: str) -> int | None:
        """Write one record without syncing it; the ticket to ``wait`` on, or ``None``.

        Refuses to write when the file carries a different schema, so a newer
        journal is never corrupted by an older writer.
        """
        line = encode(event, key)
        if len(line) > MAX_RECORD_BYTES or type(event.seq) is not int:
            return None
        with self._lock:
            if self._write_uncertain or self.rollback_seq is not None:
                return None
            try:
                if self._fd is None and not self._open_group():
                    return None
                return self._write_record(event.seq, line)
            except OSError:
                return None
            finally:
                if self._fd is not None and self._staged == self._durable:
                    self._close_group()  # nothing pending: the record was refused

    def _open_group(self) -> bool:
        """Lock and verify the journal before the first pending record. Holds _lock."""
        held = self._file_lock._advisory_lock()
        held.__enter__()
        fd = None
        try:
            if self._quarantined():
                return False
            try:
                mark = self._read_commit()
            except _CommitMarkUnreadable:
                self.recovery_error = "journal_commit_unreadable"
                self._write_uncertain = True
                return False
            # A surviving commit mark is evidence of an existing journal;
            # do not recreate a missing file or replace a higher watermark.
            try:
                fd = self._open_regular(os.O_RDWR | os.O_APPEND |
                                        (os.O_CREAT if mark is None else 0))
            except FileNotFoundError:
                self.recovery_error = "journal_commit_regression"
                self._write_uncertain = True
                return False
            size = os.fstat(fd).st_size
            if mark is not None and not self._mark_matches_file(fd, size, mark):
                self.recovery_error = "journal_commit_regression"
                self._write_uncertain = True
                return False
            if size and os.read(fd, len(_HEADER)) != _HEADER:
                return False
            following = self._next_sequence(fd, size)
            if following is None:
                return False
            self._end = self._durable_end = size
            self._end_seq = self._durable_seq = following - 1
            self._new_file = not size
            self._fd, self._held, fd = fd, held, None
            return True
        finally:
            if self._fd is None:
                if fd is not None:
                    os.close(fd)
                held.__exit__(None, None, None)

    def _write_record(self, seq: int, line: bytes) -> int | None:
        fd, size = self._fd, self._end
        data = (_HEADER if not size else b"") + line
        if (seq > MAX_RECOVERY_RECORDS or seq != self._end_seq + 1
                or size + len(data) > MAX_JOURNAL_BYTES or os.fstat(fd).st_size != size):
            return None
        try:
            pending = memoryview(data)
            while pending:
                written = os.write(fd, pending)
                if written <= 0:
                    raise OSError("journal write made no progress")
                pending = pending[written:]
        except OSError:
            # Do not let a failed write poison subsequent sequence numbers
            # or masquerade as a committed event on restart.
            try:
                os.ftruncate(fd, size)
                if self._staged == self._durable:
                    os.fsync(fd)
            except OSError:
                # Outcome unknown: stop this writer until explicit
                # recovery; a later append must not hide the fault.
                self.recovery_error = "journal_commit_uncertain"
                self._write_uncertain = True
            return None
        self._end, self._end_seq = size + len(data), seq
        self._staged += 1
        return self._staged

    def _close_group(self) -> None:
        fd, held = self._fd, self._held
        self._fd = self._held = None
        try:
            os.close(fd)
        finally:
            held.__exit__(None, None, None)

    def pending_ticket(self) -> int:
        """The ticket covering everything staged but not yet durable; 0 when idle."""
        with self._lock:
            return self._staged if self._fd is not None else 0

    def wait(self, ticket: int) -> str:
        """Block until ``ticket`` is durable: ``""``, or why it was dropped.

        The first waiter commits for the group; call without any lock that a
        writer needs, or nobody can join.
        """
        while True:
            with self._cond:
                while True:
                    for low, high, reason in self._failures:
                        if low < ticket <= high:
                            return reason
                    if ticket <= self._durable:
                        return ""
                    if not self._syncing:
                        break
                    self._cond.wait()
                self._syncing = True
            self._commit_group()

    def drain(self) -> str:
        """Commit whatever is pending."""
        ticket = self.pending_ticket()
        return self.wait(ticket) if ticket else ""

    def rolled_back(self) -> None:
        """The owner dropped its state beyond ``rollback_seq``; accept records again."""
        with self._lock:
            self.rollback_seq = None

    def _commit_group(self) -> None:
        """Sync what is written, publish the mark over it, and wake the group."""
        finished = False
        try:
            time.sleep(GROUP_WINDOW)
            with self._lock:
                ticket, end, seq = self._staged, self._end, self._end_seq
                fd, new_file = self._fd, self._new_file
            try:
                os.fsync(fd)
                if new_file:
                    self._sync_parent()
            except OSError:
                self._fail_group(discard=True)
                finished = True
                return
            # The records are durable, but the acknowledgement also depends on
            # durable watermark publication. Preserve them if that is ambiguous.
            try:
                self._write_commit(seq, end)
            except OSError:
                self._fail_group(discard=False)
                finished = True
                return
            with self._lock:
                self._durable, self._durable_end, self._durable_seq = ticket, end, seq
                self._new_file = False
                self.commits += 1
                if self._staged == ticket:
                    self._close_group()
            finished = True
        finally:
            try:
                if not finished:
                    self._fail_group(discard=False)
            finally:
                with self._cond:
                    self._syncing = False
                    self._cond.notify_all()

    def _fail_group(self, *, discard: bool) -> None:
        """Refuse every pending record; ``discard`` also cuts them from the file."""
        with self._lock:
            if self._fd is None:
                return
            reason = "journal_uncertain"
            if discard:
                try:
                    os.ftruncate(self._fd, self._durable_end)
                    os.fsync(self._fd)
                    reason = "journal_unavailable"
                except OSError:
                    pass
            if reason == "journal_uncertain":
                self.recovery_error = "journal_commit_uncertain"
                self._write_uncertain = True
            self._failures.append((self._durable, self._staged, reason))
            self.rollback_seq = self._durable_seq
            self._durable = self._staged
            self._close_group()

    def rewrite(self, records) -> bool:
        """Atomically replace the whole history with ``records``; False leaves it unchanged
        or, if publication is uncertain, fences this writer.

        The old commit mark is removed first: a crash then leaves the old journal
        unmarked or the new one unmarked, and both are complete histories.
        """
        lines = [encode(event, key) for event, key in records]
        data = _HEADER + b"".join(lines)
        if (len(records) > MAX_RECOVERY_RECORDS or len(data) > MAX_JOURNAL_BYTES
                or any(len(line) > MAX_RECORD_BYTES for line in lines)):
            return False
        self.drain()
        try:
            with self._lock, self._file_lock._advisory_lock():
                if self._write_uncertain or self.rollback_seq is not None or self._quarantined():
                    return False
                self._commit_path().unlink(missing_ok=True)
                self._sync_parent()
                before = self._inode()
                try:
                    store.replace_bytes(self.path, data, durable=True)
                    self._sync_parent()
                    if records:
                        self._write_commit(records[-1][0].seq, len(data))
                except OSError:
                    if self._inode() != before:  # the new segment may be what a restart reads
                        self.recovery_error = "journal_commit_uncertain"
                        self._write_uncertain = True
                    return False
            return True
        except OSError:
            return False

    def _inode(self) -> int | None:
        try:
            return self.path.lstat().st_ino
        except FileNotFoundError:
            return None

    def recover_records(self) -> list[tuple[room_store.Event, str]]:
        """The longest valid committed prefix as (event, key) pairs.

        Only a bounded incomplete EOF tail is repaired. Complete corrupt
        records and unsupported schemas are preserved and fence the writer;
        an unrecognised header is quarantined rather than silently reset.
        """
        self.drain()
        try:
            with self._lock, self._file_lock._advisory_lock():
                if self._quarantined():
                    self.recovery_error = "journal_quarantined"
                    self._write_uncertain = True
                    return []
                try:
                    handle = os.fdopen(self._open_regular(os.O_RDWR), "r+b")
                except FileNotFoundError:
                    if self._repair_would_lose_a_commit([], 0, 0):
                        self._write_uncertain = True
                    return []
                with handle:
                    size = os.fstat(handle.fileno()).st_size
                    if not size:
                        if self._repair_would_lose_a_commit([], 0, 0):
                            self._write_uncertain = True
                        return []
                    if size > MAX_JOURNAL_BYTES:
                        self.recovery_error = "journal_byte_limit"
                        self._write_uncertain = True
                        return []
                    header = handle.readline(128)
                    if len(header) < len(_HEADER) and _HEADER.startswith(header):
                        # Torn first append: only part of the header reached disk,
                        # so nothing was acknowledged. Repair like any torn tail
                        # unless a commit mark proves history existed.
                        if self._repair_would_lose_a_commit([], 0, size):
                            self._write_uncertain = True
                            return []
                        self._truncate(handle, 0)
                        return []
                    match = _HEADER_RE.fullmatch(header)
                    if match is None or int(match.group(1)) < SCHEMA:
                        invalid_header = True
                        records: list[tuple[room_store.Event, str]] = []
                        consumed = size
                    elif int(match.group(1)) > SCHEMA:
                        self.recovery_error = "journal_schema_unsupported"
                        self._write_uncertain = True
                        return []
                    else:
                        invalid_header = False
                        records = []
                        seen_keys: set[str] = set()
                        torn = False
                        consumed = handle.tell()
                        try:
                            mark = self._read_commit()
                        except _CommitMarkUnreadable:
                            mark = None  # judged again below, which fails closed
                        while consumed < size:
                            if len(records) >= MAX_RECOVERY_RECORDS:
                                # Capacity exhaustion is not corruption. Never
                                # truncate valid committed history to fit RAM.
                                self.recovery_error = "journal_record_limit"
                                self._write_uncertain = True
                                return []
                            line = handle.readline(MAX_RECORD_BYTES + 1)
                            if len(line) > MAX_RECORD_BYTES:
                                self.recovery_error = "journal_record_oversized"
                                self._write_uncertain = True
                                return records
                            if not line.endswith(b"\n"):
                                break  # bounded incomplete EOF tail only
                            if b"\0" in line and mark is not None and consumed >= mark[1]:
                                # No record holds NUL bytes, and beyond the mark
                                # none was acknowledged: a group torn by power loss.
                                size = consumed
                                torn = True
                                break
                            parsed = _decode(line[:-1])
                            if (parsed is None or parsed[0].seq != len(records) + 1
                                    or parsed[1] in seen_keys):
                                # A complete record may have been acknowledged
                                # before storage corruption. Never roll back
                                # committed history based on a checksum failure.
                                self.recovery_error = "journal_record_corrupt"
                                self._write_uncertain = True
                                return records
                            seen_keys.add(parsed[1])
                            records.append(parsed)
                            consumed += len(line)
                    if not invalid_header:
                        # Even a clean EOF can have lost whole acknowledged
                        # records. Never accept or repair below the watermark.
                        if self._repair_would_lose_a_commit(records, consumed, size,
                                                            handle.fileno()):
                            self._write_uncertain = True
                            return records
                        if consumed != size or torn:
                            self._truncate(handle, consumed)
                        # A complete record may survive an ambiguous watermark
                        # write. Before exposing recovered receipts, make the
                        # entire recovered prefix durable, including its mark.
                        if records and self.recovery_error is None:
                            try:
                                os.fsync(handle.fileno())
                                self._write_commit(records[-1][0].seq, consumed)
                            except OSError:
                                self.recovery_error = "journal_commit_uncertain"
                                self._write_uncertain = True
                if invalid_header:
                    self._quarantine()
                    self.recovery_error = "journal_header_invalid"
                    self._write_uncertain = True
                    return []
                return records
        except (OSError, ValueError, RecursionError):
            self.recovery_error = "journal_read_failed"
            self._write_uncertain = True
            return []

    def recover(self) -> list[room_store.Event]:
        """Diagnostic valid prefix; only an incomplete EOF tail is repaired."""
        return [event for event, _key in self.recover_records()]

    def _truncate(self, handle, size: int) -> None:
        try:
            handle.truncate(size)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            self.recovery_error = "journal_repair_failed"
            self._write_uncertain = True

    def quarantine_tail(self, records: list[tuple[room_store.Event, str]], keep: int) -> Path | None:
        """Keep ``records[:keep]`` live; preserve the whole original aside (#2817).

        The original journal (and its commit mark) move to a fresh
        ``.tail-quarantine`` name via the shared store helper, then the valid
        prefix is rewritten with a matching mark. Returns the quarantine path,
        or ``None`` when the original could not be moved (nothing changed).
        """
        with self._lock, self._file_lock._advisory_lock():
            suffix, n = ".tail-quarantine", 0
            while self.path.with_name(self.path.name + suffix).exists():
                n += 1
                suffix = f".tail-quarantine.{n}"
            if not store.quarantine(self.path, suffix):
                return None
            store.quarantine(self._commit_path(), suffix)
            try:
                if keep:
                    data = _HEADER + b"".join(encode(e, k) for e, k in records[:keep])
                    store.replace_bytes(self.path, data, durable=True)
                    self._write_commit(records[keep - 1][0].seq, len(data))
                self._sync_parent()
            except OSError:
                self.recovery_error = "journal_quarantine_failed"
                self._write_uncertain = True
            return self.path.with_name(self.path.name + suffix)

    def _quarantine(self) -> None:
        try:
            self.path.replace(self.path.with_name(self.path.name + ".corrupt"))
            self._sync_parent()
        except OSError:
            pass


def open_store(path) -> room_store.RoomStore:
    """Recover a durable store from ``path``; new committed events are journaled there."""
    journal = RoomJournal(path)
    records = journal.recover_records()
    if journal.recovery_error is not None:
        raise JournalRecoveryError(journal.recovery_error)
    events = [event for event, _key in records]
    notice = None
    keep, queue, ids = _replayable_fold(events)
    if keep < len(events):
        # Owner decision (#2817): keep the replayable prefix, preserve the bad
        # tail aside and start with a visible notice. Repaired once; later
        # starts replay cleanly and never re-quarantine.
        moved = journal.quarantine_tail(records, keep)
        if moved is None or journal.recovery_error is not None:
            raise JournalRecoveryError(journal.recovery_error or "journal_invalid_event")
        dropped = len(events) - keep
        notice = (f"Room history had {dropped} unreadable trailing event(s); kept "
                  f"{keep} and saved the original as {moved.name}.")
        records, events = records[:keep], events[:keep]
    room = room_store.RoomStore(events=events, journal=journal)
    room.restore_keys(records)
    room.seed_fold(queue, ids)
    room.recovery_notice = notice
    return room


def recovered_items(path) -> tuple[list[str] | None, str | None]:
    """``(items, notice)`` for a restart; items is ``None`` when there is no usable journal.

    A journal that cannot be trusted is preserved aside (#2817), never read in part and
    never left blocking edits: the caller falls back to its checkpoint and says so.
    """
    journal = RoomJournal(path)
    if not os.path.lexists(journal.path) and not os.path.lexists(journal._commit_path()):
        return None, None
    try:
        room = open_store(path)
    except JournalRecoveryError as exc:
        damaged = journal.path.with_name(journal.path.name + ".corrupt")
        if os.path.lexists(damaged):
            store.quarantine(damaged, ".saved")
        journal.quarantine_tail([], 0)
        return None, (f"Up Next history was damaged ({exc}). It was saved aside and the "
                      "queue was restored from the last saved copy.")
    return [item for item, _title in room.queue], room.recovery_notice


def queue_for(checkpoint: Path, log) -> list[str] | None:
    """The journal's queue beside ``checkpoint``, reporting any recovery notice to ``log``."""
    items, notice = recovered_items(Path(checkpoint).with_name(JOURNAL_NAME))
    if notice:
        log(notice)
    return items


def follow(room, checkpoint: Path, saved, complete: bool, log) -> None:
    """Start ``room``'s fresh segment and mark the loaded ``checkpoint`` as following it.

    An incomplete restore is not marked, so the next start still reads every saved
    item (a drive may be back by then).
    """
    room.start_journal(Path(checkpoint).with_name(JOURNAL_NAME))
    if saved is None:
        return
    try:
        room_checkpoint.set_journaled(Path(checkpoint), saved.payload, complete and room.journaled)
    except OSError as exc:
        log(f"Room queue checkpoint was not updated: {exc}")


def _replayable_fold(events: list[room_store.Event]) -> tuple[int, list[tuple[str, str]], set]:
    """``(length, queue, ids)`` of the replayable prefix, folded in place.

    ``room_store.apply`` copies the queue per event, far too slow for a restart (#9374).
    """
    order: list[str] = []
    titles: dict[str, str] = {}
    ids: set = set()
    keep = 0
    for event in events:
        try:
            room_store._validate([], event, ids)
        except ValueError:
            break
        if event.kind == room_store.CLEAR:
            order.clear()
            ids.clear()
        elif event.kind == room_store.ADD:
            order.insert(len(order) if event.index < 0 else event.index, event.item)
            titles[event.item] = event.title
            ids.add(event.item)
        else:
            order.remove(event.item)
            if event.kind == room_store.REMOVE:
                ids.discard(event.item)
            else:
                order.insert(max(0, event.index), event.item)
        keep += 1
    return keep, [(item, titles[item]) for item in order], ids
