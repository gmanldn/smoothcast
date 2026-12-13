"""Bounded on-disk segment store for the progressive rendition (#5032/#5063).

Worker-owned: the root is chosen by the worker, never by a request. Names on
disk derive only from a validated generation digest and an integer sequence
(or the fixed init slot). Publication is write-temp, fsync, atomic rename, so
a reader sees a whole verified file or nothing. Reads re-verify size and
SHA-256 against ledger evidence. Single owner serialises mutations.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil

from portal_local_progressive import MAX_BYTES, MAX_SEGMENTS

_GEN = re.compile(r"[0-9a-f]{64}")
INIT = "init"


def _slot(key):
    if key == INIT:
        return "init.mp4"
    if type(key) is int and 0 <= key < MAX_SEGMENTS:
        return f"{key}.m4s"
    return None


class SegmentStore:
    def __init__(self, root, generation, *, byte_limit=MAX_BYTES):
        if (not isinstance(generation, str) or _GEN.fullmatch(generation) is None
                or type(byte_limit) is not int or not 0 < byte_limit <= MAX_BYTES):
            raise ValueError("invalid segment store parameters")
        self.generation = generation
        self._limit = byte_limit
        self._dir = os.path.join(os.fspath(root), generation)
        self._sizes = {}
        self._closed = False
        os.makedirs(self._dir, mode=0o700, exist_ok=True)

    def _total(self):
        return sum(self._sizes.values())

    def put(self, key, data):
        """Publish bytes atomically; return ``(size, digest)`` or None."""
        name = _slot(key)
        if (self._closed or name is None or not isinstance(data, (bytes, bytearray))
                or not data):
            return None
        if self._total() - self._sizes.get(key, 0) + len(data) > self._limit:
            return None
        tmp = os.path.join(self._dir, f".tmp-{os.getpid()}-{name}")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, os.path.join(self._dir, name))
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return None
        self._sizes[key] = len(data)
        return len(data), hashlib.sha256(data).hexdigest()

    def read(self, key, size, digest):
        """Return bytes only if on-disk size and digest match the evidence."""
        name = _slot(key)
        if (self._closed or name is None or key not in self._sizes
                or self._sizes[key] != size):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(os.path.join(self._dir, name), flags)
            with os.fdopen(fd, "rb") as handle:
                data = handle.read(size + 1)
        except OSError:
            return None
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            return None
        return data

    def close(self):
        """Cancel or generation change: remove every file; later calls fail."""
        self._closed = True
        self._sizes.clear()
        shutil.rmtree(self._dir, ignore_errors=True)


def sweep(root, keep_generation=None):
    """Remove stale generation directories under the worker's root."""
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    removed = 0
    for name in names:
        path = os.path.join(root, name)
        if (_GEN.fullmatch(name) and name != keep_generation
                and os.path.isdir(path) and not os.path.islink(path)):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed
