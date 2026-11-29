"""Small private, per-install SQLite store for diagnostics and activity.

Only the keys in ``system_facts`` are persisted. Activity is deliberately
bounded and local: callers must opt in by appending a compact event.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import paths
import version

DB_NAME = "install-state.sqlite3"
ACTIVITY_LIMIT = 2_000
DETAIL_LIMIT = 2_048
BUSY_TIMEOUT_MS = 1_500


def _running_install_root() -> Path:
    """Find the stable source or frozen application root without temp paths."""
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parents[1]
    executable = Path(sys.executable).resolve()
    for candidate in (executable.parent, *executable.parents):
        if candidate.parent.name == "releases":
            return candidate.parent.parent
    return executable.parent


def database_path(install_root: Path | None = None) -> Path:
    """Return a private state path unique to this stable installation root.

    A path-derived opaque directory keeps two independent installs from
    sharing UUIDs or diagnostics, while remaining stable when managed
    generations switch beneath the same installation root. The real path is
    never persisted or exposed in the database path.
    """
    if install_root is None:
        install_root = _running_install_root()
    stable_root = version.installation_root(Path(install_root)).resolve()
    identity = hashlib.sha256(os.fsencode(os.path.normcase(str(stable_root)))).hexdigest()[:32]
    state_root = paths.ensure_private(paths.install_state_dir())
    per_install = paths.ensure_private(state_root / "installs" / identity)
    return per_install / DB_NAME


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000,
                                 isolation_level=None)
    connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    return connection


def _system_facts() -> dict[str, str]:
    """A fixed allowlist; never read arbitrary environment or user content."""
    return {
        "os_name": platform.system()[:64],
        "os_release": platform.release()[:128],
        "architecture": platform.machine()[:64],
        "python_version": platform.python_version()[:32],
        "sqlite_version": sqlite3.sqlite_version[:32],
        "install_kind": "frozen" if getattr(sys, "frozen", False) else "source",
    }


def initialize(path: Path | None = None) -> dict[str, str]:
    """Create/migrate atomically and refresh safe install facts.

    The install UUID and first-seen value are created once and survive upgrades.
    A failed migration rolls back and is raised to the caller.
    """
    target = Path(path) if path is not None else database_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        try:
            target.parent.chmod(0o700)
        except OSError:
            pass
    connection = _connect(target)
    try:
        connection.execute("BEGIN IMMEDIATE")
        schema = connection.execute("PRAGMA user_version").fetchone()[0]
        if schema > 1:
            raise RuntimeError(f"install database schema {schema} is newer than this app")
        if schema == 0:
            connection.execute("""CREATE TABLE metadata (
                key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
            connection.execute("""CREATE TABLE activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at REAL NOT NULL,
                event_type TEXT NOT NULL CHECK(length(event_type) <= 64),
                details_json TEXT NOT NULL CHECK(length(details_json) <= 2048))""")
            connection.execute("CREATE INDEX activity_time_idx ON activity(occurred_at, id)")
            connection.execute("PRAGMA user_version=1")
        now = str(time.time())
        old = dict(connection.execute("SELECT key, value FROM metadata"))
        facts = _system_facts()
        facts.update({
            "install_id": old.get("install_id") or str(uuid.uuid4()),
            "first_seen": old.get("first_seen") or now,
            "last_seen": now,
            "app_version": version.__version__,
            "build_commit": version.RUNNING_REVISION or "unknown",
            "schema_version": "1",
        })
        connection.executemany(
            "INSERT INTO metadata(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            facts.items(),
        )
        connection.execute(
            "INSERT INTO activity(occurred_at, event_type, details_json) VALUES (?, ?, ?)",
            (time.time(), "application_start", json.dumps({
                "app_version": version.__version__,
                "build_commit": version.RUNNING_REVISION or "unknown",
            }, separators=(",", ":"))),
        )
        connection.execute(
            "DELETE FROM activity WHERE id NOT IN "
            "(SELECT id FROM activity ORDER BY occurred_at DESC, id DESC LIMIT ?)",
            (ACTIVITY_LIMIT,),
        )
        connection.commit()
        return facts
    except BaseException:  # noqa: BLE001 - roll back the transaction on any failure, then re-raise
        connection.rollback()
        raise
    finally:
        connection.close()


def metadata(path: Path | None = None) -> dict[str, str]:
    """Return persisted metadata without triggering a migration."""
    target = Path(path) if path is not None else database_path()
    with _connect(target) as connection:
        return dict(connection.execute("SELECT key, value FROM metadata"))


def append_activity(event_type: str, details: dict[str, Any] | None = None,
                    *, path: Path | None = None, limit: int = ACTIVITY_LIMIT) -> int:
    """Append one compact event, trim oldest rows, and return its row id."""
    if not isinstance(event_type, str) or not event_type or len(event_type) > 64:
        raise ValueError("event_type must contain 1 to 64 characters")
    if limit < 1:
        raise ValueError("limit must be positive")
    payload = json.dumps(details or {}, ensure_ascii=True, separators=(",", ":"),
                         sort_keys=True)
    if len(payload) > DETAIL_LIMIT:
        raise ValueError(f"activity details exceed {DETAIL_LIMIT} characters")
    target = Path(path) if path is not None else database_path()
    connection = _connect(target)
    try:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            "INSERT INTO activity(occurred_at, event_type, details_json) VALUES (?, ?, ?)",
            (time.time(), event_type, payload),
        )
        connection.execute(
            "DELETE FROM activity WHERE id NOT IN "
            "(SELECT id FROM activity ORDER BY occurred_at DESC, id DESC LIMIT ?)",
            (limit,),
        )
        connection.commit()
        return int(cursor.lastrowid)
    except BaseException:  # noqa: BLE001 - roll back the transaction on any failure, then re-raise
        connection.rollback()
        raise
    finally:
        connection.close()


def recent_activity(*, path: Path | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Read newest activity first, with a caller-bounded result size."""
    if not 1 <= limit <= ACTIVITY_LIMIT:
        raise ValueError(f"limit must be between 1 and {ACTIVITY_LIMIT}")
    target = Path(path) if path is not None else database_path()
    with _connect(target) as connection:
        rows = connection.execute(
            "SELECT id, occurred_at, event_type, details_json FROM activity "
            "ORDER BY occurred_at DESC, id DESC LIMIT ?", (limit,),
        ).fetchall()
    return [{"id": row[0], "occurred_at": row[1], "event_type": row[2],
             "details": json.loads(row[3])} for row in rows]
