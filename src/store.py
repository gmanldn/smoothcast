"""Atomic, schema-versioned JSON store (ARCH-13, #701).

``Store(path, schema)`` replaces ad-hoc ``json.dump``/``os.replace`` pairs:
writes go to a temp file in the same directory, are fsynced, then renamed over
the target, so a crash leaves the old or the new file and never a torn one.
Reads never raise: a missing, corrupt, non-object or foreign-schema file reads
as the default, so a bad file can never block start-up.

Exemptions (#701; allowlist in tests/test_store.py): ``install_store`` (SQLite,
``user_version``), ``exporters`` (user-owned export files via ``replace_bytes``),
the HLS migration marker, the demo config and media/upload renames. Private JSON
(room checkpoint etc.) reaches Store via ``cache_privacy.write_private_json_atomic``.
``cache_privacy`` writers (loudness, restart_intent, version, link_acquisition) use Store unframed
(``schema=None``) by design. ``config_control`` is a deliberate exemption: its own
``schema_version`` + MIGRATIONS + ``.lock`` + ``.bak``, refuses writes on a newer schema, and a
Store frame would break reads by the previous version.
``set_aside_notice()`` tells the user once at start-up about ``.corrupt``/``.future`` files.
"""
from __future__ import annotations

import errno
import json
import logging
import os
import random
import tempfile
import threading
import time
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator


def classify_error(exc: OSError) -> str:
    """A stable, user-presentable reason for a failed save (#701)."""
    import errno
    code = getattr(exc, "errno", None)
    if code in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return "disk_full"
    if code in (errno.EACCES, errno.EPERM, errno.EROFS):
        return "permission_denied"
    return "io_error"


def is_sqlite_corruption(exc: BaseException) -> bool:
    """Positive corruption evidence only; never mistake admission/I/O for damage.

    Python 3.10 lacks sqlite_errorcode. Recognise only SQLite's precise legacy
    corruption messages there. Result codes (including extended codes) take
    precedence when present. The caller decides whether its domain is rebuildable.
    """
    import sqlite3

    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code & 0xff in (11, 26)  # SQLITE_CORRUPT, SQLITE_NOTADB
    return str(exc).lower() in ("database disk image is malformed", "file is not a database")


QUARANTINED: list[str] = []  # names of corrupt records set aside this run (#701)
FUTURE_SET_ASIDE: list[str] = []  # names of newer-schema records set aside this run (#701)


def set_aside_notice() -> str | None:
    """One user-facing sentence for records set aside this run, or None (#701)."""
    parts = []
    if QUARANTINED:
        parts.append("A damaged settings file was set aside and defaults were used: "
                     + ", ".join(QUARANTINED[:3]))
    if FUTURE_SET_ASIDE:
        parts.append("A file saved by a newer SmoothCast was kept aside (.future) and defaults "
                     "were used: " + ", ".join(FUTURE_SET_ASIDE[:3]))
    return " ".join(parts) or None

# Each live Store owns its lock strongly. Retired records need no registry entry.
_PATH_LOCKS: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()
_PATH_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    """Serialize this process' Store instances that point at one record."""
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def _replace(src: Path | str, dst: Path | str) -> None:
    """``os.replace`` that waits out a transient Windows sharing violation.

    A scanner or reader briefly holding the target or temp file makes Windows raise
    PermissionError; the hold lasts milliseconds, so retry for a bounded time. POSIX
    never needs it and fails on the first attempt. The interval stays short and jittered:
    a reader reopening the file in a loop leaves only brief gaps, which a growing backoff
    sampled too rarely to hit (#9784).
    """
    deadline = time.monotonic() + 5
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
            time.sleep(random.uniform(0.001, 0.005))


def _fsync_dir(directory: Path) -> None:
    """Best-effort directory fsync so a completed rename survives power loss (POSIX)."""
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def promote_file(src: Path | str, dst: Path | str, *, durable: bool = True,
                 mode: int | None = None, keep_source: bool = False) -> Path:
    """Atomically promote an already-written file *src* to *dst* (#2819).

    For large or streamed artifacts (``.part`` downloads) that cannot go through
    ``replace_bytes``. *src* must sit in the same directory as *dst* so the rename
    is atomic. The data is fsynced when *durable*, *mode* (if given) is applied
    before the rename, the rename retries a transient Windows sharing violation,
    and the directory is fsynced afterwards. On failure the source is removed
    unless *keep_source* (resumable partials); the original error is re-raised.
    """
    source, target = Path(src), Path(dst)
    if os.path.abspath(source.parent) != os.path.abspath(target.parent):
        raise ValueError("promote_file needs src and dst in the same directory")
    try:
        if durable:
            fd = os.open(source, os.O_RDWR | getattr(os, "O_BINARY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if mode is not None:
            os.chmod(source, mode)
        _replace(source, target)
    except BaseException:  # noqa: BLE001, RUF100 - clean up the partial, then re-raise unchanged
        if not keep_source:
            try:
                os.unlink(source)
            except OSError:
                pass
        raise
    if durable:
        _fsync_dir(target.parent)
    return target


def move_file(src: Path | str, dst: Path | str) -> Path:
    """Atomically move an already-complete file to *dst* in another directory.

    ``promote_file`` publishes within one directory; this is the cross-directory
    form for a verified file handed to a cache that owns its own job directory.
    Same-filesystem only (raises ``OSError`` otherwise, so the caller can copy),
    keeps the source on failure, retries a transient Windows sharing violation
    and fsyncs the destination directory afterwards.
    """
    target = Path(dst)
    _replace(src, target)
    _fsync_dir(target.parent)
    return target


def replace_bytes(path: Path | str, payload: bytes, *, durable: bool = True,
                  before_replace: Callable[[], None] | None = None,
                  mode: int | None = None) -> None:
    """Atomically replace *path* with exact *payload* bytes, owner-only (#2163).

    For records that cannot use ``Store`` framing (exact bytes, compact ASCII
    protocols). The temp file is created exclusively next to the target, every
    byte is written (short writes retried), fsynced when *durable*, then renamed
    over the target. Raises ``OSError`` and leaves no temp file on failure.
    Directory durability stays with the caller, which owns its ordering.
    *before_replace* runs after the data is durable and before the rename (a
    crash-injection point); if it raises, the temp file is removed. *mode*, when
    given, is applied to the temp file before the rename (never a window where the
    target exists with the wrong permissions).
    """
    target = Path(path)
    fd, name = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=target.parent)
    try:
        try:
            # mkstemp already creates the file owner-only (0600) on every OS.
            pending = memoryview(payload)
            while pending:
                written = os.write(fd, pending)
                if written <= 0:
                    raise OSError(errno.EIO, "atomic write made no progress")
                pending = pending[written:]
            if durable:
                os.fsync(fd)
        finally:
            os.close(fd)
        if mode is not None:
            os.chmod(name, mode)
        if before_replace is not None:
            before_replace()
        _replace(name, target)
    except BaseException:  # noqa: BLE001, RUF100 - remove the temp file, then re-raise unchanged
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


def create_exclusive(path: Path | str, payload: bytes, *, mode: int = 0o600,
                     durable: bool = True) -> None:
    """Create *path* with *payload* only if it does not exist (#701).

    Exclusive-create for secrets and markers where a second creator must lose,
    not overwrite. The bytes go to a private temp file, then ``os.link`` publishes
    them under the target name, so the target never exists half-written and exactly
    one concurrent creator wins. Raises ``FileExistsError`` when the target exists;
    the temp file is always removed. Without hard-link support it falls back to a
    plain ``O_EXCL`` create.
    """
    target = Path(path)
    fd, name = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=target.parent)
    try:
        try:
            pending = memoryview(payload)
            while pending:
                written = os.write(fd, pending)
                if written <= 0:
                    raise OSError(errno.EIO, "exclusive create made no progress")
                pending = pending[written:]
            if durable:
                os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(name, mode)
        try:
            os.link(name, target)
        except (FileExistsError, IsADirectoryError):
            raise
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS):
                raise
            out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode)
            try:
                with os.fdopen(out, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    if durable:
                        os.fsync(handle.fileno())
            except BaseException:  # noqa: BLE001, RUF100 - never leave a torn target for the next creator
                try:
                    os.unlink(target)
                except OSError:
                    pass
                raise
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass
    if durable:
        _fsync_dir(target.parent)


def quarantine(path: Path | str, suffix: str) -> bool:
    """Move an unreadable record aside, never deleting user data. False if it failed."""
    source = Path(path)
    try:
        os.replace(source, source.with_name(source.name + suffix))
    except OSError:
        return False
    return True


def _report_write_error(store: "Store", exc: OSError) -> None:
    store.last_error = classify_error(exc)
    store.last_detail = f"{type(exc).__name__}: {exc}"[:200]  # diagnosable cause (#6463)
    try:
        import errors
        errors.record("app.save_failed", {"file": store.path.name, "reason": store.last_error})
    except Exception:  # noqa: BLE001 - diagnostics must never turn a failed save into a crash
        pass


class Store:
    def __init__(self, path: Path | str, schema: int | None = 1, *,
                 migrate: Callable[[dict, int], dict | None] | None = None) -> None:
        self.path = Path(path)
        self.schema = int(schema) if schema is not None else None
        self._migrate = migrate
        self._lock = _thread_lock(self.path)
        self.last_error: str | None = None  # reason for the latest failed write
        self.last_detail: str | None = None  # underlying exception text of that failure

    @contextmanager
    def _advisory_lock(self) -> Iterator[None]:
        """Lock a stable sidecar file across processes on POSIX and Windows.

        Keep the sidecar after releasing it: unlinking a lock file can split
        waiters across two inodes and let concurrent writers enter together.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = self.path.with_name(self.path.name + ".lock")
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        locked = False
        msvcrt: Any = None
        try:
            if os.name == "nt":
                msvcrt = __import__("msvcrt")

                # msvcrt permits locking past EOF. Never initialise the sidecar
                # before locking: another process may already hold byte zero.
                while True:
                    os.lseek(fd, 0, os.SEEK_SET)
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError as exc:
                        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                            raise
                        time.sleep(0.05)
            else:
                fcntl = __import__("fcntl")

                fcntl.flock(fd, fcntl.LOCK_EX)
                locked = True
            yield
        finally:
            if locked:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl = __import__("fcntl")

                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def read(self, default: dict[str, Any] | None = None) -> dict[str, Any]:
        fallback = dict(default or {})
        if not self.path.exists():
            return fallback
        try:
            with self._lock, self._advisory_lock():
                return self._read_locked(fallback)
        except OSError:
            return fallback

    def _read_locked(self, fallback: dict[str, Any]) -> dict[str, Any]:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except OSError:
            return fallback
        except (ValueError, RecursionError):  # nested-too-deep JSON is corrupt too
            self._quarantine()  # unparseable: keep it for the owner, start clean
            return fallback
        if not isinstance(raw, dict):
            self._quarantine()
            return fallback
        if self.schema is None:
            return raw  # Preserve an established unframed JSON object format.
        found = raw.get("_schema", 1)
        data = {k: v for k, v in raw.items() if k != "_schema"}
        if found == self.schema:
            return data
        if self._migrate is not None and isinstance(found, int) and found < self.schema:
            try:
                migrated = self._migrate(data, found)
            except Exception:  # noqa: BLE001 - a bad migration reads as default
                return fallback
            return migrated if isinstance(migrated, dict) else fallback
        self._set_aside_future(found)  # newer or unknown schema: never guess, never overwrite
        return fallback

    def _set_aside_future(self, found: Any) -> None:
        """Keep a newer-version file as ``.future`` so a later write cannot destroy it."""
        if quarantine(self.path, ".future"):
            if self.path.name not in FUTURE_SET_ASIDE:
                FUTURE_SET_ASIDE.append(self.path.name)
            try:
                import errors
                errors.record("app.store_future_schema",
                              {"file": self.path.name, "found": str(found)[:16], "supported": self.schema})
            except Exception:  # noqa: BLE001, RUF100 - diagnostics must never block start-up
                logging.getLogger(__name__).debug("could not record app.store_future_schema", exc_info=True)

    def _quarantine(self) -> None:
        """Move a corrupt file aside (never delete user data) so it is not re-read."""
        try:
            os.replace(self.path, self.path.with_name(self.path.name + ".corrupt"))
            if self.path.name not in QUARANTINED:
                QUARANTINED.append(self.path.name)
        except OSError:
            return
        try:
            import errors
            errors.record("app.store_corrupt_set_aside", {"file": self.path.name})
        except Exception:  # noqa: BLE001, RUF100 - diagnostics must never block start-up
            logging.getLogger(__name__).debug("could not record app.store_corrupt_set_aside", exc_info=True)

    def write(self, data: dict[str, Any], *, raise_errors: bool = False) -> bool:
        """Atomically replace the file; optionally propagate I/O errors to the caller."""
        try:
            with self._lock, self._advisory_lock():
                return self._write_locked(data, raise_errors=raise_errors)
        except OSError as exc:
            _report_write_error(self, exc)
            if raise_errors:
                raise
            return False

    def _write_locked(self, data: dict[str, Any], *, raise_errors: bool = False) -> bool:
        record = data if self.schema is None else {**data, "_schema": self.schema}
        payload = json.dumps(record, indent=2, sort_keys=True)
        tmp: Path | None = None
        try:
            fd, name = tempfile.mkstemp(
                prefix=f".{self.path.name}-", suffix=".tmp", dir=self.path.parent,
            )
            tmp = Path(name)
            # mkstemp creates the file owner-only (0600) on every OS.
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:  # same bytes on every OS
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            _replace(tmp, self.path)
        except OSError as exc:
            if raise_errors:
                raise
            _report_write_error(self, exc)
            return False
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        self.last_error = None
        return True

    def update(self, change: Callable[[dict], None], default: dict[str, Any] | None = None) -> bool:
        """Read-modify-write while holding the per-record process lock."""
        try:
            with self._lock, self._advisory_lock():
                data = self._read_locked(dict(default or {}))
                change(data)
                return self._write_locked(data)
        except OSError as exc:
            _report_write_error(self, exc)
            return False

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass
