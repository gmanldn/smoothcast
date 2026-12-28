"""Durable command journal with receipts (#5765, parent #5757). Bounded, one writer.

Each command keeps one identity (``command_id``) and one ordered ``seq``.
``append`` is one transaction and idempotent: a replay returns the original
row, never a second one, so a committed ACK is never lost or duplicated. Receipt
status moves only forward (accepted -> executing -> terminal) and a terminal
status is final. Reads return the ordered committed prefix only. Statuses reuse
:mod:`command_receipt`.
"""
from __future__ import annotations

from command_receipt import ACCEPTED, EXECUTING, TERMINAL
from sqlite_busy import connect_bounded

MAX_ROWS = 1000
MAX_ID, MAX_ACTION, MAX_ARG, MAX_MESSAGE = 128, 64, 1024, 512  # bytes of text per row
SCHEMA_VERSION = 1


class JournalVersionError(RuntimeError):
    """The journal was written by a newer build; this one must not write to it (no dual writer)."""


_SCHEMA = ("CREATE TABLE IF NOT EXISTS command_journal ("
           "seq INTEGER PRIMARY KEY AUTOINCREMENT, command_id TEXT NOT NULL UNIQUE, "
           "action TEXT NOT NULL, arg TEXT, status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '')")
_COLS = "seq, command_id, action, arg, status, message"
_KEYS = ("seq", "command_id", "action", "arg", "status", "message")


class CommandJournal:
    def __init__(self, path: str, max_rows: int = MAX_ROWS) -> None:
        self._db = connect_bounded(path, "background", isolation_level=None, check_same_thread=False)
        self._max = max_rows
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
            self._migrate()
        except BaseException:  # noqa: BLE001 - undo the partial open/transaction then re-raise
            self._db.close()
            raise

    def _migrate(self) -> None:
        """Create or adopt the schema in one transaction; refuse a newer one untouched."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise JournalVersionError(f"journal schema {version} is newer than {SCHEMA_VERSION}")
            self._db.execute(_SCHEMA)
            if version != SCHEMA_VERSION:
                self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self._db.execute("COMMIT")
        except BaseException:  # noqa: BLE001 - undo the partial open/transaction then re-raise
            self._db.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._db.close()

    def _row(self, command_id: str) -> dict | None:
        r = self._db.execute(f"SELECT {_COLS} FROM command_journal WHERE command_id=?", (command_id,)).fetchone()
        return dict(zip(_KEYS, r)) if r else None

    def append(self, command_id: str, action: str, arg: object = None) -> dict:
        """Commit a new accepted command, or return the existing one on replay.

        An identity or action that is empty, not text or over its cap is refused: truncating
        it could alias two commands onto one receipt. ``arg`` is display-only and is clipped.
        """
        for name, value, cap in (("command_id", command_id, MAX_ID), ("action", action, MAX_ACTION)):
            if isinstance(value, str) and not 0 < len(value) <= cap:  # non-text falls to the NOT NULL check
                raise ValueError(f"{name} must be 1..{cap} characters")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute("INSERT INTO command_journal (command_id, action, arg, status) VALUES (?,?,?,?) "
                             "ON CONFLICT(command_id) DO NOTHING", (command_id, action, None if arg is None else str(arg)[:MAX_ARG], ACCEPTED))
            # Trim oldest terminal rows only: a pending command is never forgotten.
            self._db.execute("DELETE FROM command_journal WHERE status IN (%s) AND seq <= "
                             "(SELECT MAX(seq) FROM command_journal) - ?" % ",".join("?" * len(TERMINAL)),
                             (*sorted(TERMINAL), self._max))
            self._db.execute("COMMIT")
        except BaseException:  # noqa: BLE001, RUF100 - roll back, then re-raise
            self._db.execute("ROLLBACK")
            raise
        return self._row(command_id)

    def settle(self, command_id: str, status: str, message: str = "") -> bool:
        """Advance a receipt; False when unknown, already terminal, or moving backwards."""
        if status != EXECUTING and status not in TERMINAL:
            return False
        cur = self._db.execute("UPDATE command_journal SET status=?, message=? "
                               "WHERE command_id=? AND status IN (?,?)",
                               (status, str(message)[:MAX_MESSAGE], command_id, ACCEPTED, EXECUTING))
        return cur.rowcount == 1

    def get(self, command_id: str) -> dict | None:
        return self._row(command_id)

    def prefix(self, after_seq: int = 0, limit: int = 100) -> list[dict]:
        rows = self._db.execute(f"SELECT {_COLS} FROM command_journal WHERE seq>? ORDER BY seq LIMIT ?",
                                (after_seq, max(1, min(limit, self._max)))).fetchall()
        return [dict(zip(_KEYS, r)) for r in rows]

    def pending(self) -> list[dict]:
        """Commands accepted/executing: what a restart must resolve (never silently lost)."""
        rows = self._db.execute(f"SELECT {_COLS} FROM command_journal WHERE status IN (?,?) ORDER BY seq",
                                (ACCEPTED, EXECUTING)).fetchall()
        return [dict(zip(_KEYS, r)) for r in rows]
