"""Small private, per-install SQLite store for diagnostics and activity.

Only the keys in ``system_facts`` are persisted. Activity is deliberately
bounded and local: callers must opt in by appending a compact event.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import attempt_log
import paths
import version

DB_NAME = "install-state.sqlite3"
ACTIVITY_LIMIT = 2_000
ACTIVITY_MAX_AGE_S = 30 * 24 * 60 * 60
DETAIL_LIMIT = 2_048
BUSY_TIMEOUT_MS = 1_500
SCHEMA_VERSION = 2
# A machine-wide installer runs as root/SYSTEM; it must never create or write a
# user's per-user database because that would leave the user's diagnostic state
# owned by a privileged account. An operator who really needs the default path
# from a privileged process opts in explicitly (#820).
PRIVILEGED_OVERRIDE_ENV = "SMOOTHCAST_ALLOW_PRIVILEGED_STORE"
_recorder: object | None = None      # bounded off-foreground activity recorder (#822)
# Controlled vocabulary for the producer boundary (#822). Only these detail
# keys may be enqueued, so a producer cannot attach an arbitrary field name;
# unknown keys are dropped before the event reaches the store.
ACTIVITY_DETAIL_KEYS = frozenset({
    "app_version", "build_commit", "channel",       # install identity
    "reason", "result", "protocol",                 # controlled outcome vocabulary
    "duration_ms",                                   # optional measurement
    # Service-runner boot telemetry (#3765): timings, counts and fixed labels only.
    "ready_ms", "portal_ms", "receiver_ms", "receiver", "restarts", "exit_class",
    "shutdown_ms", "daemons", "windows", "blocker_pid", "blocker_profile",
})
# The value redactor strips media paths and tokens but not network identifiers,
# so the boundary also rejects a URL scheme or an IPv4 literal in a value.
_URL_OR_IP = re.compile(r"://|\b\d{1,3}(?:\.\d{1,3}){3}\b")
# Switching a fresh database to WAL takes an exclusive lock that SQLite's busy
# handler does not always cover, so two simultaneous first-time opens can raise
# "database is locked". Retry briefly; writers stay serialized either way by
# BEGIN IMMEDIATE + busy_timeout below.
_WAL_ATTEMPTS = 20
_WAL_RETRY_SECONDS = 0.05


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

    Mapping: the install identity is a SHA-256 of the case-normalised stable
    installation root (never the version tree or release directory), stored
    under the per-user ``paths.install_state_dir()``. Therefore two install
    roots get distinct databases, an upgrade/repair of the same root reuses
    one, and two OS users get separate databases even for the same root.
    Owner-only permissions and never running the init as root are the caller's
    responsibility. The real path is never persisted in the database.
    """
    if install_root is None:
        install_root = _running_install_root()
    stable_root = version.installation_root(Path(install_root)).resolve()
    identity = hashlib.sha256(os.fsencode(os.path.normcase(str(stable_root)))).hexdigest()[:32]
    state_root = paths.ensure_private(paths.install_state_dir())
    per_install = paths.ensure_private(state_root / "installs" / identity)
    return per_install / DB_NAME


def _privileged_owner() -> str | None:
    """Label the privileged account this process runs as, or ``None``.

    POSIX ``root`` (uid 0) and the Windows ``SYSTEM`` account are the two
    identities a machine-wide installer runs as. Detecting them is pure and
    never raises: an unavailable platform hook means "not privileged".
    """
    if os.name == "nt":
        name = (os.environ.get("USERNAME") or "").strip().lower()
        return "SYSTEM" if name in {"system", "local system", "localsystem", "$system"} else None
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return None
    try:
        return "root" if geteuid() == 0 else None
    except OSError:  # noqa: BLE001 - a failed platform probe is not a privileged owner
        return None


def _refuse_privileged_default_store(path: Path | None) -> None:
    """Refuse to create or write the per-user database from a privileged account.

    A machine-wide install runs as ``root``/``SYSTEM`` and must hand
    initialization to the target user rather than leaving that user's
    diagnostic state owned by a privileged account. Callers that pass an
    explicit ``path`` own that decision and are never blocked; an operator can
    set ``SMOOTHCAST_ALLOW_PRIVILEGED_STORE=1`` to override the default path.
    """
    if path is not None:
        return
    owner = _privileged_owner()
    if owner is None or os.environ.get(PRIVILEGED_OVERRIDE_ENV) == "1":
        return
    raise RuntimeError(
        f"refusing to write a per-user install database as {owner}; run SmoothCast "
        f"as the owning user, or set {PRIVILEGED_OVERRIDE_ENV}=1 to override")


def _connect(path: Path) -> sqlite3.Connection:
    """Open a write transaction with a single bounded initial lock budget."""
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    # The WAL retry loop owns its wait; a SQLite busy handler on every
    # attempt would multiply the configured timeout by _WAL_ATTEMPTS.
    connection = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        connection.execute("PRAGMA busy_timeout=0")
        _enable_write_ahead_log(connection, deadline=deadline)
        # Keep SQLite's internal busy handler disabled until admission.
        # Its cumulative sleep schedule is platform-dependent and a delayed
        # native retry can start another wait after our deadline has passed.
        _admit_statement(connection, "PRAGMA synchronous=NORMAL", deadline)
        connection.execute("PRAGMA busy_timeout=0")
        _admit_statement(connection, "BEGIN IMMEDIATE", deadline)
        # Once admitted, normal transaction operations retain their existing
        # busy policy (including commit in rollback-journal mode).
        connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        return connection
    except BaseException:  # noqa: BLE001 - close partially opened connection even on interruption, then re-raise
        connection.close()
        raise


def _admit_statement(connection: sqlite3.Connection, sql: str, deadline: float) -> None:
    """Retry only lock contention, with no new wait after the shared deadline."""
    while True:
        try:
            connection.execute(sql)
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            # Python 3.10 has no sqlite_errorcode; recognise SQLite's standard
            # lock wording rather than retrying corruption or I/O failures.
            locked = (code & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                      if isinstance(code, int) else
                      str(exc).lower().startswith(("database is locked", "database table is locked",
                                                  "database schema is locked")))
            remaining = deadline - time.monotonic()
            if not locked or remaining <= 0:
                raise
            time.sleep(min(_WAL_RETRY_SECONDS, remaining))
            if time.monotonic() >= deadline:
                raise


def _enable_write_ahead_log(connection: sqlite3.Connection, *, deadline: float | None = None) -> None:
    """Best-effort WAL switch, retrying within the caller's nonblocking budget."""
    if deadline is None:
        deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    for attempt in range(_WAL_ATTEMPTS):
        if time.monotonic() >= deadline:
            return
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError:
            remaining = deadline - time.monotonic()
            if attempt + 1 == _WAL_ATTEMPTS or remaining <= 0:
                return
            time.sleep(min(_WAL_RETRY_SECONDS, remaining))


def _connect_reader(path: Path) -> sqlite3.Connection:
    """Open without switching journal mode or writing to the file.

    An older build must be able to inspect a newer schema without resetting it,
    so readers never change ``journal_mode`` (which alone rewrites the file) and
    forbid writes with ``query_only``. The database must already exist.
    """
    connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000,
                                 isolation_level=None)
    connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    connection.execute("PRAGMA query_only=ON")
    return connection


def _memory_bucket() -> str:
    """A coarse total-RAM bucket; 'unknown' where the platform will not report it."""
    sysconf = getattr(os, "sysconf", None)
    if sysconf is None:
        return "unknown"
    try:
        total = sysconf("SC_PHYS_PAGES") * sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError):
        return "unknown"
    if total <= 0:
        return "unknown"
    for ceiling, label in ((2 << 30, "<=2GiB"), (4 << 30, "<=4GiB"),
                           (8 << 30, "<=8GiB"), (16 << 30, "<=16GiB")):
        if total <= ceiling:
            return label
    return ">16GiB"


def _media_backend_status() -> str:
    """Whether every bundled media backend resolves; runs no tool and reads no path.

    ``media_tools.probe`` only resolves tool locations, so this is safe on the
    install path. A missing or unreadable probe stays 'unknown'.
    """
    try:
        import media_tools
        return "ready" if media_tools.probe().get("ok") else "incomplete"
    except Exception:  # noqa: BLE001 - a probe failure must not break the snapshot
        return "unknown"


def _ffmpeg_version_fact() -> str:
    """The cached verified FFmpeg release, or 'unknown' before any cast probes it.

    Reads only the in-process cache from ``ffmpeg_compat``; it never runs
    FFmpeg, so the install snapshot stays cheap.
    """
    try:
        import ffmpeg_compat
        version = ffmpeg_compat.verified_version()
    except Exception:  # noqa: BLE001 - a probe failure must not break the snapshot
        return "unknown"
    return f"{version[0]}.{version[1]}" if version else "unknown"


def _system_facts() -> dict[str, str]:
    """A fixed allowlist; never read arbitrary environment or user content."""
    return {
        "os_name": platform.system()[:64],
        "os_release": platform.release()[:128],
        "architecture": platform.machine()[:64],
        "python_version": platform.python_version()[:32],
        "runtime": platform.python_implementation()[:32],
        "sqlite_version": sqlite3.sqlite_version[:32],
        "logical_cores": str(os.cpu_count() or 0),
        "memory_bucket": _memory_bucket(),
        "install_kind": "frozen" if getattr(sys, "frozen", False) else "source",
        "media_backends": _media_backend_status(),
        "ffmpeg_version": _ffmpeg_version_fact(),
        "observed_at": _utc_now(),
    }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _usable_install_id(value: object) -> bool:
    """A stored id is kept only if it is a bounded, printable, encodable string."""
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        return False
    if value != value.strip() or not value.isprintable():
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def initialize(path: Path | None = None, *, record_start: bool = True) -> dict[str, str]:
    """Create/migrate atomically and refresh safe install facts.

    The install UUID and first-seen value are created once and survive upgrades.
    A failed migration rolls back and is raised to the caller.

    ``record_start`` appends the ``application_start`` activity row. Only the
    process launch passes True; later callers in the same process (such as the
    update-activation record) only need the store ready, and a second start row
    would make starts outnumber stops and hide real unclean exits (#2351).
    """
    _refuse_privileged_default_store(path)
    target = Path(path) if path is not None else database_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        try:
            target.parent.chmod(0o700)
        except OSError:
            pass
    connection = _connect(target)
    try:
        schema = connection.execute("PRAGMA user_version").fetchone()[0]
        if schema > SCHEMA_VERSION:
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
            schema = 1
        now = str(time.time())
        old = dict(connection.execute("SELECT key, value FROM metadata"))
        facts = _system_facts()
        facts.update({
            "install_id": (old["install_id"] if _usable_install_id(old.get("install_id"))
                           else str(uuid.uuid4())),
            "first_seen": old.get("first_seen") or now,
            "last_seen": now,
            "app_version": version.__version__,
            "build_commit": version.RUNNING_REVISION or "unknown",
            "schema_version": str(SCHEMA_VERSION),
        })
        connection.executemany(
            "INSERT INTO metadata(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            facts.items(),
        )
        if schema == 1:
            connection.execute("""CREATE TABLE installed_state (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                install_id TEXT NOT NULL,
                first_installed_at TEXT NOT NULL,
                installed_version TEXT NOT NULL,
                installed_revision TEXT NOT NULL,
                package_family TEXT NOT NULL,
                update_channel TEXT NOT NULL,
                last_successful_activation_at TEXT
            )""")
            try:
                first_installed_at = datetime.fromtimestamp(
                    float(facts["first_seen"]), timezone.utc).isoformat(timespec="seconds")
            except (OverflowError, OSError, ValueError):
                first_installed_at = _utc_now()
            # A v1 launch record proves which build ran, not that an update
            # activation was acknowledged. Keep installed identity unknown
            # until the activation owner explicitly records that success.
            connection.execute("""INSERT INTO installed_state (
                singleton, install_id, first_installed_at, installed_version,
                installed_revision, package_family, update_channel,
                last_successful_activation_at
            ) VALUES (1, ?, ?, 'unknown', 'unknown', ?, 'unknown', NULL)""",
                               (facts["install_id"], first_installed_at,
                                facts["install_kind"]))
            connection.execute("PRAGMA user_version=2")
        if record_start:
            connection.execute(
                "INSERT INTO activity(occurred_at, event_type, details_json) VALUES (?, ?, ?)",
                (time.time(), "application_start", json.dumps({
                    "app_version": version.__version__,
                    "build_commit": version.RUNNING_REVISION or "unknown",
                }, separators=(",", ":"))),
            )
        connection.execute(
            "DELETE FROM activity WHERE (occurred_at, id) <= "
            "(SELECT occurred_at, id FROM activity ORDER BY occurred_at DESC, id DESC LIMIT 1 OFFSET ?)",
            (ACTIVITY_LIMIT,),
        )
        connection.execute("DELETE FROM activity WHERE occurred_at < ?",
                           (time.time() - ACTIVITY_MAX_AGE_S,))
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
    with _connect_reader(target) as connection:
        return dict(connection.execute("SELECT key, value FROM metadata"))


def installed_state(path: Path | None = None) -> dict[str, str | None]:
    """Return the last acknowledged installed identity without guessing from the running build."""
    target = Path(path) if path is not None else database_path()
    with _connect_reader(target) as connection:
        row = connection.execute("""SELECT install_id, first_installed_at,
            installed_version, installed_revision, package_family, update_channel,
            last_successful_activation_at FROM installed_state WHERE singleton=1""").fetchone()
    if row is None:
        raise RuntimeError("installed state is not initialized")
    keys = ("install_id", "first_installed_at", "installed_version", "installed_revision",
            "package_family", "update_channel", "last_successful_activation_at")
    return dict(zip(keys, row))


def record_successful_activation(*, app_version: str | None = None,
                                 build_revision: str | None = None,
                                 package_family: str | None = None,
                                 channel: str = "unknown",
                                 path: Path | None = None) -> None:
    """Persist installed identity only after the activation owner confirms success.

    Callers must catch store failures so diagnostic state cannot invalidate a
    verified update. This function deliberately does not acknowledge activation.
    """
    values = {
        "app_version": (app_version[:64] if isinstance(app_version, str) and app_version else
                        version.__version__),
        "build_revision": (build_revision[:64] if isinstance(build_revision, str) and build_revision else
                           version.RUNNING_REVISION or "unknown"),
        "package_family": (package_family[:64] if isinstance(package_family, str) and package_family else
                           _system_facts()["install_kind"]),
        "channel": channel if channel in ("develop", "main") else "unknown",
        "activated_at": _utc_now(),
    }
    _refuse_privileged_default_store(path)
    target = Path(path) if path is not None else database_path()
    connection = _connect(target)
    try:
        schema = connection.execute("PRAGMA user_version").fetchone()[0]
        if schema != SCHEMA_VERSION:
            raise RuntimeError("installed state is not initialized for this schema")
        cursor = connection.execute("""UPDATE installed_state SET
            installed_version=?, installed_revision=?, package_family=?, update_channel=?,
            last_successful_activation_at=? WHERE singleton=1""",
                                   (values["app_version"], values["build_revision"],
                                    values["package_family"], values["channel"],
                                    values["activated_at"]))
        if cursor.rowcount != 1:
            raise RuntimeError("installed state row is missing")
        # A retried activation for the same committed revision must not add a
        # second event (#822); only a new revision records a new row.
        payload = json.dumps({
            "app_version": values["app_version"],
            "build_commit": values["build_revision"],
            "channel": values["channel"],
        }, separators=(",", ":"))
        latest = connection.execute(
            "SELECT details_json FROM activity WHERE event_type='activation_success' "
            "ORDER BY occurred_at DESC, id DESC LIMIT 1").fetchone()
        if latest is None or latest[0] != payload:
            connection.execute(
                "INSERT INTO activity(occurred_at, event_type, details_json) VALUES (?, ?, ?)",
                (time.time(), "activation_success", payload),
            )
        connection.execute(
            "DELETE FROM activity WHERE (occurred_at, id) <= "
            "(SELECT occurred_at, id FROM activity ORDER BY occurred_at DESC, id DESC LIMIT 1 OFFSET ?)",
            (ACTIVITY_LIMIT,),
        )
        connection.execute("DELETE FROM activity WHERE occurred_at < ?",
                           (time.time() - ACTIVITY_MAX_AGE_S,))
        connection.commit()
    except BaseException:  # noqa: BLE001 - preserve prior state on any failed write
        connection.rollback()
        raise
    finally:
        connection.close()


def _redact_value(value: Any) -> Any:
    """Strip paths and credential-like tokens from a detail value (#822).

    Producers must still send only allowlisted fields; this is a last guard so a
    mistake cannot persist a media path or token in the local activity store.
    """
    if isinstance(value, str):
        return attempt_log.redact(value)
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


def _activity_payload(event_type: str, details: dict[str, Any] | None) -> str:
    if not isinstance(event_type, str) or not event_type or len(event_type) > 64:
        raise ValueError("event_type must contain 1 to 64 characters")
    payload = json.dumps(_redact_value(details or {}), ensure_ascii=True,
                         separators=(",", ":"), sort_keys=True)
    if len(payload) > DETAIL_LIMIT:
        raise ValueError(f"activity details exceed {DETAIL_LIMIT} characters")
    return payload


def append_activity(event_type: str, details: dict[str, Any] | None = None,
                    *, path: Path | None = None, limit: int = ACTIVITY_LIMIT) -> int:
    """Append one compact event, trim oldest rows, and return its row id."""
    if limit < 1:
        raise ValueError("limit must be positive")
    payload = _activity_payload(event_type, details)
    _refuse_privileged_default_store(path)
    target = Path(path) if path is not None else database_path()
    connection = _connect(target)
    try:
        cursor = connection.execute(
            "INSERT INTO activity(occurred_at, event_type, details_json) VALUES (?, ?, ?)",
            (time.time(), event_type, payload),
        )
        connection.execute(
            "DELETE FROM activity WHERE (occurred_at, id) <= "
            "(SELECT occurred_at, id FROM activity ORDER BY occurred_at DESC, id DESC LIMIT 1 OFFSET ?)",
            (ACTIVITY_LIMIT,),
        )
        connection.execute("DELETE FROM activity WHERE occurred_at < ?",
                           (time.time() - ACTIVITY_MAX_AGE_S,))
        connection.commit()
        return int(cursor.lastrowid)
    except BaseException:  # noqa: BLE001 - roll back the transaction on any failure, then re-raise
        connection.rollback()
        raise
    finally:
        connection.close()


def append_activity_batch(events: tuple[tuple[str, dict[str, Any]], ...],
                          *, path: Path | None = None) -> int:
    """Persist one recorder batch atomically and trim activity once per transaction."""
    if not events:
        return 0
    prepared = [(event_type, _activity_payload(event_type, details))
                for event_type, details in events]
    _refuse_privileged_default_store(path)
    target = Path(path) if path is not None else database_path()
    connection = _connect(target)
    try:
        connection.executemany(
            "INSERT INTO activity(occurred_at, event_type, details_json) VALUES (?, ?, ?)",
            ((time.time(), event_type, payload) for event_type, payload in prepared),
        )
        connection.execute(
            "DELETE FROM activity WHERE (occurred_at, id) <= "
            "(SELECT occurred_at, id FROM activity ORDER BY occurred_at DESC, id DESC LIMIT 1 OFFSET ?)",
            (ACTIVITY_LIMIT,),
        )
        connection.execute("DELETE FROM activity WHERE occurred_at < ?",
                           (time.time() - ACTIVITY_MAX_AGE_S,))
        connection.commit()
        return len(prepared)
    except BaseException:  # noqa: BLE001 - roll back the complete batch on any failure
        connection.rollback()
        raise
    finally:
        connection.close()


def clear_activity(*, path: Path | None = None) -> int:
    """Delete every local activity row (never install identity) and return the count."""
    target = Path(path) if path is not None else database_path()
    if not target.exists():
        return 0
    connection = _connect(target)
    try:
        cursor = connection.execute("DELETE FROM activity")
        connection.commit()
        return int(cursor.rowcount)
    except BaseException:  # noqa: BLE001 - roll back the transaction on any failure, then re-raise
        connection.rollback()
        raise
    finally:
        connection.close()


def start_activity_recorder(*, runtime=None, after_drain=None) -> None:
    """Start the bounded off-foreground activity recorder once (idempotent, never raises).

    ``after_drain`` is an optional zero-argument sampler run on the recorder worker
    after each drain. The caller supplies it, so this module never imports the
    diagnostics that read its metadata (no import cycle, #2173).
    """
    global _recorder
    if _recorder is not None:
        return
    try:
        import activity_recorder

        _recorder = activity_recorder.start(
            lambda event_type, details: append_activity(event_type, details),
            batch_sink=lambda events: append_activity_batch(events),
            after_drain=after_drain,
            **({} if runtime is None else {"runtime": runtime}))
    except Exception:  # noqa: BLE001 - diagnostics must never affect activation or playback
        _recorder = None


def _sanitize_details(details: Any) -> dict[str, Any]:
    """Keep only allowlisted keys with controlled scalar values (#822).

    The producer boundary is the last place to stop an identifier the value
    redactor cannot strip: an unknown field name, a nested structure, or a
    string value carrying a URL scheme or IPv4 literal is dropped before the
    event reaches the store.
    """
    if not isinstance(details, dict):
        return {}
    safe: dict[str, Any] = {}
    for key, value in details.items():
        if key not in ACTIVITY_DETAIL_KEYS:
            continue
        if isinstance(value, (int, float)):            # includes bool
            safe[key] = value
        elif isinstance(value, str):
            text = value[:64]
            safe[key] = "<redacted>" if _URL_OR_IP.search(text) else text
    return safe


def record_event(event_type: str, details: dict[str, Any] | None = None) -> bool:
    """Enqueue one bounded activity event; never blocks and never raises (#822)."""
    try:
        if _recorder is None:
            return False
        return _recorder.record(event_type, _sanitize_details(details))
    except Exception:  # noqa: BLE001 - diagnostics must never affect playback
        return False


def flush_activity() -> int:
    """Drain queued activity to the store; best-effort, never raises."""
    try:
        return _recorder.drain() if _recorder is not None else 0
    except Exception:  # noqa: BLE001 - diagnostics must never affect playback
        return 0


def note_shutdown(*, path: Path | None = None) -> None:
    """Best-effort final activity note: flush the queue, then record the stop (#822).

    Called from the application's shutdown path. It never raises and never
    creates a database: with no initialized store it is a no-op.
    """
    try:
        flush_activity()
        target = Path(path) if path is not None else database_path()
        if target.exists():
            append_activity("application_stop", path=target)
    except Exception:  # noqa: BLE001 - shutdown diagnostics must never raise
        return


def recent_activity(*, path: Path | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Read newest activity first, with a caller-bounded result size."""
    if not 1 <= limit <= ACTIVITY_LIMIT:
        raise ValueError(f"limit must be between 1 and {ACTIVITY_LIMIT}")
    target = Path(path) if path is not None else database_path()
    with _connect_reader(target) as connection:
        rows = connection.execute(
            "SELECT id, occurred_at, event_type, details_json FROM activity "
            "ORDER BY occurred_at DESC, id DESC LIMIT ?", (limit,),
        ).fetchall()
    return [{"id": row[0], "occurred_at": row[1], "event_type": row[2],
             "details": json.loads(row[3])} for row in rows]


def activity_summary(*, path: Path | None = None) -> dict[str, Any]:
    """A bounded count of retained activity rows by event type, for support exports."""
    target = Path(path) if path is not None else database_path()
    if not target.exists():
        return {"total": 0, "by_type": {}}
    with _connect_reader(target) as connection:
        rows = connection.execute(
            "SELECT event_type, COUNT(*) FROM activity GROUP BY event_type "
            "ORDER BY event_type").fetchall()
    by_type = {str(row[0]): int(row[1]) for row in rows}
    return {"total": sum(by_type.values()), "by_type": by_type}
