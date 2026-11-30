"""Atomic, schema-versioned JSON store (ARCH-13, #701).

``Store(path, schema)`` replaces ad-hoc ``json.dump``/``os.replace`` pairs:
writes go to a temp file in the same directory, are fsynced, then renamed over
the target, so a crash leaves the old or the new file and never a torn one.
Reads never raise: a missing, corrupt, non-object or foreign-schema file reads
as the default, so a bad file can never block start-up.
"""
from __future__ import annotations

import errno
import json
import os
import tempfile
import threading
import time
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


QUARANTINED: list[str] = []  # names of corrupt records set aside this run (#701)

_PATH_LOCKS: dict[str, threading.RLock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    """Serialize this process' Store instances that point at one record."""
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.RLock())


def _report_write_error(store: "Store", exc: OSError) -> None:
    store.last_error = classify_error(exc)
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

                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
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
        except ValueError:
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
        return fallback  # written by a newer or unknown schema: do not guess

    def _quarantine(self) -> None:
        """Move a corrupt file aside (never delete user data) so it is not re-read."""
        try:
            os.replace(self.path, self.path.with_name(self.path.name + ".corrupt"))
            if self.path.name not in QUARANTINED:
                QUARANTINED.append(self.path.name)
        except OSError:
            pass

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
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                if os.name != "nt":
                    os.fchmod(handle.fileno(), 0o600)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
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
