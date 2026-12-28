"""Local, advisory backlog snapshot; never used to authorize a claim or ship."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import random
from pathlib import Path
import tempfile
import time
from contextlib import contextmanager

TTL_SECONDS = 10
WAIT_SECONDS = 20


class SnapshotBusy(RuntimeError):
    """Another process is refreshing; retry later rather than stampede GitHub."""


def _lock(handle):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                return False
            raise
    else:
        import fcntl
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def _read(path, key, ttl):
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
        age = time.monotonic() - row["at"]
        if row["key"] != key or not 0 <= age < ttl:
            return None
        pool, numbers = row["pool"], row["open"]
        if (not isinstance(pool, list) or not isinstance(numbers, list)
                or any(type(n) is not int or n < 1 for n in numbers)
                or len(set(numbers)) != len(numbers)):
            return None
        result = {}
        for issue in pool:
            if not isinstance(issue, dict) or type(issue.get("number")) is not int:
                return None
            n = issue["number"]
            if n in result:
                return None
            result[n] = issue
        opened = set(numbers)
        if not result.keys() <= opened:
            return None
        return result, opened
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


@contextmanager
def _temporary(directory):
    fd, name = tempfile.mkstemp(prefix="snapshot-", dir=directory)
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yield handle, path
    finally:
        path.unlink(missing_ok=True)


def backlog(directory, key, fetch, *, ttl=TTL_SECONDS, wait=WAIT_SECONDS):
    """Single-flight bounded local cache of complete read-only issue inputs."""
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    path = directory / (digest + ".json")
    cached = _read(path, key, ttl)
    if cached is not None:
        return cached
    lock = directory / (digest + ".lock")
    deadline = time.monotonic() + wait
    # OS-held lock automatically releases after process termination. Never
    # delete the lock inode: waiters may already have it open.
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        # Both flock and Windows byte-range locking support an empty file.
        # Never write a sentinel: another contender may already lock byte zero.
        while not _lock(handle):
            cached = _read(path, key, ttl)
            if cached is not None:
                return cached
            if time.monotonic() >= deadline:
                raise SnapshotBusy("fleet backlog refresh busy; retry start after a short pause")
            # Bounded jitter so many waiters do not poll the lock in lockstep.
            time.sleep(0.04 + random.random() * 0.04)
        cached = _read(path, key, ttl)
        if cached is not None:
            return cached
        pool, opened = fetch()  # complete feed or exception; never publish partial data
        with _temporary(directory) as (out, temporary):
            json.dump({"key": key, "at": time.monotonic(),
                       "pool": list(pool.values()), "open": sorted(opened)}, out)
            out.flush()
            # Windows cannot replace an open temporary file.
            out.close()
            temporary.replace(path)
        return pool, opened
