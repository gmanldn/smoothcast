"""Bounded, never-raising read of config.json for small policy modules (#1235).

A runaway, hostile or deeply nested file must degrade to "use defaults", never crash start-up or a
playback path: the read is capped, and nesting/overflow/type failures are swallowed.
"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import importlib
import json
from pathlib import Path
import random
import sys
import threading
import time
from typing import Any, Iterator

MAX_CONFIG_BYTES = 4 * 1024 * 1024
#: How long a reader waits for the writer whose replace made the file look absent.
SETTLE_TIMEOUT_S = 5.0
_FILE_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
#: Windows byte-range locks have no wait queue, so they are polled and handed off by hand.
_WINDOWS_LOCKS = sys.platform == "win32"
_LOCK_BYTE, _QUEUE_BYTE = 0, 1


def _lock_byte(lock_file: Any, offset: int, deadline: float) -> None:
    # mypy only knows these names under win32; the other branch lets tests inject a fake.
    if sys.platform == "win32":
        import msvcrt
    else:
        msvcrt = importlib.import_module("msvcrt")

    while True:
        lock_file.seek(offset)
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out locking SmoothCast settings") from exc
            time.sleep(random.uniform(0.002, 0.01))


def _unlock_byte(lock_file: Any, offset: int) -> None:
    if sys.platform == "win32":
        import msvcrt
    else:
        msvcrt = importlib.import_module("msvcrt")

    lock_file.seek(offset)
    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def advisory_lock(path: Path, timeout: float | None = None) -> Iterator[None]:
    """Serialize writers across threads and processes on all supported OSes.

    *timeout* bounds the wait (``TimeoutError``); writers pass none.
    """
    key = str(path.resolve())
    with _LOCKS_GUARD:
        thread_lock = _FILE_LOCKS.setdefault(key, threading.RLock())
    started = time.monotonic()
    if not thread_lock.acquire(timeout=-1 if timeout is None else timeout):
        raise TimeoutError("timed out locking SmoothCast settings")
    try:
        lock_path = path.with_name(path.name + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as lock_file:
            if _WINDOWS_LOCKS:
                # No data is ever read or written in the lock file, so bytes are locked even
                # while it is empty (Windows allows locking past EOF). Writing a seed byte
                # raced: the loser's write landed on the winner's mandatory lock (#2142).
                deadline = started + (30 if timeout is None else timeout)
                # Queue first, keeping that byte while waiting: a holder that saves again at
                # once must queue behind the waiter, so it cannot starve it (#9784).
                _lock_byte(lock_file, _QUEUE_BYTE, deadline)
                try:
                    _lock_byte(lock_file, _LOCK_BYTE, deadline)
                finally:
                    _unlock_byte(lock_file, _QUEUE_BYTE)
                try:
                    yield
                finally:
                    _unlock_byte(lock_file, _LOCK_BYTE)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(lock_file.fileno(),
                                    fcntl.LOCK_EX | (0 if timeout is None else fcntl.LOCK_NB))
                        break
                    except BlockingIOError as exc:
                        if time.monotonic() >= started + (timeout or 0):
                            raise TimeoutError("timed out locking SmoothCast settings") from exc
                        time.sleep(0.01)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        thread_lock.release()


def read_config(path: Path | str, max_bytes: int = MAX_CONFIG_BYTES) -> Any | None:
    """The parsed JSON value, or None when missing, oversized, unreadable or malformed."""
    def read() -> bytes:
        with open(path, "rb") as fh:
            return fh.read(max_bytes + 1)

    try:
        try:
            data = read()
        except FileNotFoundError:
            if not Path(f"{path}.lock").exists():
                return None
            # A peer may be mid-replace (#9342): absent only once its lock is free.
            with advisory_lock(Path(path), SETTLE_TIMEOUT_S):
                data = read()
        if len(data) > max_bytes:
            return None
        return json.loads(data.decode("utf-8-sig"))  # a hand-edited file may carry a BOM, as config_control tolerates
    except (OSError, ValueError, RecursionError, OverflowError, TypeError, MemoryError):
        return None
