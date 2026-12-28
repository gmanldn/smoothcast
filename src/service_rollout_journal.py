"""Durable, bounded per-service rollout intent and terminal receipt.

The service owner MUST hold its exclusive lifecycle fence across journal and
manager calls, including reconciliation. This journal serialises durable state,
not process ownership. Never recreate a missing/corrupt journal during recovery.
Operation IDs are monotonic per service; a terminal receipt cannot be replayed.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat

from sqlite_busy import connect_bounded

_VERSION = 1
_MAX_SERIAL = (1 << 63) - 1
_TERMINAL = frozenset({"committed", "rolled_back", "cancelled"})


@dataclass(frozen=True)
class Intent:
    service: str
    serial: int
    previous_sha: str
    previous_instance: str
    candidate_sha: str


@dataclass(frozen=True)
class Receipt:
    serial: int
    phase: str
    intent: Intent | None


@dataclass(frozen=True)
class RecoveryProof:
    serial: int
    service: str
    sha: str
    instance: str
    owned: bool
    healthy: bool
    continuity: bool


def _service(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", value) is not None


def _sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def _instance(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 256 and "\0" not in value


def _intent(value: object) -> bool:
    return (isinstance(value, Intent) and _service(value.service)
            and type(value.serial) is int and 0 < value.serial <= _MAX_SERIAL
            and _sha(value.previous_sha) and _sha(value.candidate_sha)
            and value.previous_sha != value.candidate_sha and _instance(value.previous_instance))


def _private(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or (not directory and info.st_nlink != 1)
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise OSError("unsafe rollout journal path")
    if os.name != "nt" and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
        raise PermissionError("rollout journal requires private owner storage")


class Journal:
    """One pre-enrolled journal per service in a trusted private owner directory."""

    def __init__(self, path: Path, service: str):
        if not _service(service):
            raise ValueError("invalid service name")
        self.path = Path(path).absolute()
        self.service = service

    def _connect(self):
        _private(self.path.parent, directory=True)
        _private(self.path)
        # A lifecycle writer, not a UI read: wait out a competing durable commit. The 150 ms
        # interactive budget raised "database is locked" on a slow disk (#9094).
        db = connect_bounded(self.path.as_uri() + "?mode=rw", "background",
                             uri=True, isolation_level=None)
        try:
            # EXTRA in rollback-journal mode also syncs the journal unlink.
            db.execute("PRAGMA synchronous=EXTRA")
            if (db.execute("PRAGMA synchronous").fetchone()[0] != 3
                    or db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"):
                raise RuntimeError("unexpected rollout journal mode")
            return db
        except BaseException:  # noqa: BLE001 - close on any incomplete open
            db.close()
            raise

    def initialise(self) -> None:
        """Explicit first enrollment only; existing files are never overwritten."""
        _private(self.path.parent, directory=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        # A crash here leaves an incomplete journal which normal open refuses.
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE rollout (id INTEGER PRIMARY KEY CHECK(id=1), "
                       "service TEXT NOT NULL, serial INTEGER NOT NULL, phase TEXT NOT NULL, "
                       "previous_sha TEXT, previous_instance TEXT, candidate_sha TEXT)")
            db.execute("INSERT INTO rollout VALUES (1, ?, 0, 'idle', NULL, NULL, NULL)", (self.service,))
            db.execute(f"PRAGMA user_version={_VERSION}")
        if os.name != "nt":
            fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _read(self, db) -> Receipt:
        if db.execute("PRAGMA user_version").fetchone()[0] != _VERSION:
            raise RuntimeError("unrecognised rollout journal schema")
        rows = db.execute("SELECT id, service, serial, phase, previous_sha, previous_instance, "
                          "candidate_sha FROM rollout LIMIT 2").fetchall()
        if len(rows) != 1 or rows[0][:2] != (1, self.service):
            raise RuntimeError("unrecognised rollout journal owner")
        _, service, serial, phase, previous, instance, candidate = rows[0]
        if serial == 0 and phase == "idle" and (previous, instance, candidate) == (None, None, None):
            return Receipt(0, "idle", None)
        intent = Intent(service, serial, previous, instance, candidate)
        if not _intent(intent) or phase not in _TERMINAL | {"intent"}:
            raise RuntimeError("invalid rollout journal receipt")
        return Receipt(serial, phase, intent)

    def read(self) -> Receipt:
        with closing(self._connect()) as db:
            return self._read(db)

    def record(self, intent: Intent, phase: str) -> bool:
        """Atomically consume a new serial or settle its exact pending intent.

        False is refusal, never idempotent permission to perform a mutation.
        Exceptions are uncertain durability: the owner must stop and reconcile.
        """
        if (not _intent(intent) or intent.service != self.service
                or not isinstance(phase, str) or phase not in _TERMINAL | {"intent"}):
            return False
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = self._read(db)
            if phase == "intent":
                if current.phase == "intent" or intent.serial != current.serial + 1:
                    return False
            elif current.phase != "intent" or current.intent != intent:
                return False
            written = db.execute("UPDATE rollout SET serial=?, phase=?, previous_sha=?, previous_instance=?, "
                                 "candidate_sha=? WHERE id=1", (intent.serial, phase, intent.previous_sha,
                                                                 intent.previous_instance, intent.candidate_sha))
            # Verify the complete receipt inside the write transaction. A
            # statement can succeed without applying the requested transition.
            # Raise rather than return False so any unexpected effect rolls back.
            if written.rowcount != 1 or self._read(db) != Receipt(intent.serial, phase, intent):
                raise RuntimeError("rollout receipt write unconfirmed")
        return True

    def reconcile(self, intent: Intent, proof: RecoveryProof) -> bool:
        """Record observed recovery; never signal or replace a process here.

        Proof must come from the fenced owner and establish actual loaded code,
        process birth, operation ownership, health and media continuity.
        """
        if (not _intent(intent) or intent.service != self.service
                or not isinstance(proof, RecoveryProof) or type(proof.serial) is not int
                or proof.serial != intent.serial or proof.service != intent.service
                or not _instance(proof.instance) or proof.owned is not True
                or proof.healthy is not True or proof.continuity is not True):
            return False
        if proof.sha == intent.candidate_sha and proof.instance != intent.previous_instance:
            return self.record(intent, "committed")
        if proof.sha == intent.previous_sha:
            return self.record(intent, "rolled_back")
        return False
