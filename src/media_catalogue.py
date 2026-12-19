"""Private, transactional local media catalogue primitives.

This module stores opaque location keys only. Callers own file verification and
must commit state=verified only after digest and byte length have been checked.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat

import cache_privacy
import sqlite_busy

SCHEMA_VERSION = 1
MAX_MEDIA_ID = 128
MAX_DIGEST = 64
MAX_NAME = 255
MAX_LOCATION_KEY = 128
MAX_BYTES = 2**53 - 1
_STATES = frozenset({"receiving", "verified", "published", "unavailable"})
_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class MediaRecord:
    media_id: str
    digest: str
    byte_length: int
    display_name: str
    state: str
    location_key: str


def _valid(record: MediaRecord) -> None:
    if (not isinstance(record.media_id, str)
            or _TOKEN.fullmatch(record.media_id) is None):
        raise ValueError("invalid media id")
    if not isinstance(record.digest, str) or _SHA256.fullmatch(record.digest) is None:
        raise ValueError("invalid media digest")
    if type(record.byte_length) is not int or not 0 <= record.byte_length <= MAX_BYTES:
        raise ValueError("invalid media length")
    if (not isinstance(record.display_name, str) or not record.display_name.strip()
            or len(record.display_name) > MAX_NAME
            or any(ord(char) < 32 or char in "/\\\x00" for char in record.display_name)):
        raise ValueError("invalid display name")
    if record.state not in _STATES:
        raise ValueError("invalid media state")
    if (not isinstance(record.location_key, str)
            or _TOKEN.fullmatch(record.location_key) is None):
        raise ValueError("invalid location key")


# Writers queue on BEGIN IMMEDIATE and each commit fsyncs (synchronous=FULL). Concurrent upload
# completions waited longer than the old 0.25 s on a slow-fsync host and failed with a false
# "could not save the media catalogue"; the shared background budget (five seconds) still bounds a genuinely stuck lock (#2142).


class MediaCatalogue:
    """One private SQLite catalogue. Creation is explicit, reopen fails closed."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).absolute()

    def _connect(self) -> sqlite3.Connection:
        if self.path.is_symlink():
            raise ValueError("catalogue database must not be a symlink")
        db = sqlite_busy.connect_bounded(self.path.as_uri() + "?mode=rw", "background",
                                         uri=True, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA user_version").fetchone() != (SCHEMA_VERSION,):
                raise ValueError("unsupported media catalogue schema")
        except BaseException:  # noqa: BLE001 - close the descriptor before re-raising
            db.close()
            raise
        return db

    def create(self) -> None:
        cache_privacy.ensure_private_directory(self.path.parent)
        descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        try:
            with closing(sqlite_busy.connect_bounded(self.path, "background", isolation_level=None)) as db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE media (
                    media_id TEXT PRIMARY KEY,
                    digest TEXT NOT NULL,
                    byte_length INTEGER NOT NULL,
                    display_name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    location_key TEXT NOT NULL
                )""")
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                db.commit()
            if os.name != "nt":
                descriptor = os.open(self.path.parent,
                                     os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        except BaseException:  # noqa: BLE001 - preserve partial bootstrap state, then re-raise
            # Leave partial bootstrap state in place. Never silently reset it.
            raise

    def put(self, record: MediaRecord) -> None:
        _valid(record)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT digest, byte_length, display_name, state, location_key "
                "FROM media WHERE media_id=?", (record.media_id,),
            ).fetchone()
            if old is not None:
                old_record = MediaRecord(record.media_id, *old)
                _valid(old_record)
                if (old_record.digest, old_record.byte_length, old_record.display_name,
                        old_record.location_key) != (record.digest, record.byte_length,
                                                      record.display_name, record.location_key):
                    raise ValueError("media id is already bound to another identity")
                if old_record.state in {"verified", "published"} and record.state == "receiving":
                    raise ValueError("verified media cannot return to receiving")
                if old_record.state == "published" and record.state == "verified":
                    raise ValueError("published media cannot return to verified")
            db.execute("""INSERT INTO media VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(media_id) DO UPDATE SET
                digest=excluded.digest, byte_length=excluded.byte_length,
                display_name=excluded.display_name, state=excluded.state,
                location_key=excluded.location_key""",
                       (record.media_id, record.digest, record.byte_length,
                        record.display_name, record.state, record.location_key))
            db.commit()

    def get(self, media_id: str) -> MediaRecord | None:
        if _TOKEN.fullmatch(media_id) is None:
            raise ValueError("invalid media id")
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT digest, byte_length, display_name, state, location_key "
                "FROM media WHERE media_id=?", (media_id,),
            ).fetchone()
        if row is None:
            return None
        record = MediaRecord(media_id, *row)
        _valid(record)
        return record

    def list(self, *, state: str | None = None) -> list[MediaRecord]:
        """Return catalogue records in stable order, optionally by lifecycle state."""
        if state is not None and state not in _STATES:
            raise ValueError("invalid media state")
        with closing(self._connect()) as db:
            if state is None:
                rows = db.execute(
                    "SELECT media_id, digest, byte_length, display_name, state, location_key "
                    "FROM media ORDER BY media_id",
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT media_id, digest, byte_length, display_name, state, location_key "
                    "FROM media WHERE state=? ORDER BY media_id", (state,),
                ).fetchall()
        records = [MediaRecord(*row) for row in rows]
        for record in records:
            _valid(record)
        return records

    def complete(self, media_id: str, digest: str, byte_length: int) -> None:
        """Mark complete only after caller supplies the observed content identity."""
        if _SHA256.fullmatch(digest) is None or type(byte_length) is not int:
            raise ValueError("invalid observed content identity")
        record = self.get(media_id)
        if record is None:
            raise ValueError("unknown media id")
        if (record.digest, record.byte_length) != (digest, byte_length):
            raise ValueError("observed content does not match catalogue reservation")
        self.put(MediaRecord(record.media_id, record.digest, record.byte_length,
                             record.display_name, "verified", record.location_key))

    @staticmethod
    def digest_file(path: Path) -> tuple[str, int]:
        """Incrementally identify one regular, non-symlink file."""
        digest = hashlib.sha256()
        length = 0
        fd = os.open(Path(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0))  # text mode drops CR/0x1A on Windows
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("media source must be a regular file")
            with os.fdopen(fd, "rb") as source:
                fd = -1
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
                    length += len(block)
        finally:
            if fd >= 0:
                os.close(fd)
        return digest.hexdigest(), length
