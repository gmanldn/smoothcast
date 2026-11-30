"""Durable committed room journal (MESH2-04, #1231 first slice).

The authoritative room store's committed event prefix persists as an
append-only, checksummed, schema-versioned log. Recovery reads the longest
valid prefix and truncates a torn or corrupt tail instead of guessing, so a
crash mid-append can never rewrite or corrupt already-committed history.
Pure and GTK-free; callers serialize writes.
"""
from __future__ import annotations

import json
import os
import re
import threading
import zlib
from pathlib import Path

import room_store

SCHEMA = 1
MAX_RECORD_BYTES = 4096
_FIELDS = ("seq", "kind", "item", "title", "index", "key")
_HEADER = b"# smoothcast room journal schema 1\n"
_HEADER_RE = re.compile(rb"# smoothcast room journal schema (\d+)\n")


def encode(event: room_store.Event, key: str) -> bytes:
    """One checksummed JSON line for a committed event and its idempotency key."""
    fields = {name: getattr(event, name) for name in _FIELDS if name != "key"}
    fields["key"] = key
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return b"%08x %s\n" % (zlib.crc32(payload), payload)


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
        fields = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(fields, dict) or set(fields) != set(_FIELDS):
        return None
    if not (type(fields["seq"]) is int and type(fields["kind"]) is str
            and type(fields["item"]) is str and type(fields["title"]) is str
            and type(fields["index"]) is int and type(fields["key"]) is str):
        return None
    event = room_store.Event(fields["seq"], fields["kind"], fields["item"],
                             fields["title"], fields["index"])
    return event, fields["key"]


class RoomJournal:
    """Append-only committed-event log with bounded recovery."""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._write_uncertain = False

    def append(self, event: room_store.Event, key: str) -> bool:
        """Durably append one committed event and its idempotency key; False on failure.

        Refuses to write when the file carries a different schema, so a newer
        journal is never corrupted by an older writer.
        """
        line = encode(event, key)
        if len(line) > MAX_RECORD_BYTES:
            return False
        try:
            with self._lock:
                if self._write_uncertain:
                    return False
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
                try:
                    size = os.fstat(fd).st_size
                    if size and os.read(fd, len(_HEADER)) != _HEADER:
                        return False
                    try:
                        pending = memoryview((_HEADER if not size else b"") + line)
                        while pending:
                            written = os.write(fd, pending)
                            if written <= 0:
                                raise OSError("journal write made no progress")
                            pending = pending[written:]
                        os.fsync(fd)
                    except OSError:
                        # Do not let a failed append poison subsequent sequence
                        # numbers or masquerade as a committed event on restart.
                        try:
                            os.ftruncate(fd, size)
                            os.fsync(fd)
                        except OSError:
                            # Outcome unknown: stop this writer until explicit
                            # recovery; a later append must not hide the fault.
                            self._write_uncertain = True
                        return False
                finally:
                    os.close(fd)
            return True
        except OSError:
            return False

    def recover_records(self) -> list[tuple[room_store.Event, str]]:
        """The longest valid committed prefix as (event, key) pairs.

        A torn or corrupt tail is truncated; a newer schema is refused without
        rewriting it; an unrecognised header is quarantined aside rather than
        silently reset.
        """
        try:
            data = self.path.read_bytes()
        except OSError:
            return []
        if not data:
            return []
        match = _HEADER_RE.match(data)
        if match is None:
            self._quarantine()
            return []
        if int(match.group(1)) != SCHEMA:
            if int(match.group(1)) > SCHEMA:
                return []
            self._quarantine()
            return []
        records: list[tuple[room_store.Event, str]] = []
        consumed = pos = len(_HEADER)
        while pos < len(data):
            newline = data.find(b"\n", pos)
            if newline < 0:
                break                          # torn tail: no terminating newline
            parsed = _decode(data[pos:newline])
            pos = newline + 1
            if parsed is None or parsed[0].seq != len(records) + 1:
                break                          # corrupt or non-monotonic: keep the prefix
            records.append(parsed)
            consumed = pos
        if consumed != len(data):
            self._truncate(consumed)
        return records

    def recover(self) -> list[room_store.Event]:
        """The longest valid committed prefix; a torn or corrupt tail is truncated."""
        return [event for event, _key in self.recover_records()]

    def _truncate(self, size: int) -> None:
        try:
            with open(self.path, "r+b") as handle:
                handle.truncate(size)
        except OSError:
            pass

    def _quarantine(self) -> None:
        try:
            self.path.replace(self.path.with_name(self.path.name + ".corrupt"))
        except OSError:
            pass


def open_store(path) -> room_store.RoomStore:
    """Recover a durable store from ``path``; new committed events are journaled there."""
    journal = RoomJournal(path)
    records = journal.recover_records()
    store = room_store.RoomStore(events=[event for event, _key in records], journal=journal)
    store.restore_keys(records)
    return store
