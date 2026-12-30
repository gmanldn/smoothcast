"""Cheap, stable media identity that survives rename and move (issue #366).

``content_key`` is SHA-256 over (size, first/middle/last 4 MiB). It costs a few
reads even for huge files, so watched state, resume points and replicas can key
on the *content* instead of the path.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import threading
from collections import OrderedDict

import task_runtime

CHUNK = 4 * 1024 * 1024
PREFIX = "qh:"


def quick_hash(path: str | os.PathLike[str]) -> str:
    """Return ``qh:<32 hex>`` for a regular file; raises OSError on read failure."""
    path = Path(path)
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        hasher.update(str(size).encode("ascii"))
        if size <= 3 * CHUNK:
            hasher.update(handle.read())
        else:
            for offset in (0, (size - CHUNK) // 2, size - CHUNK):
                handle.seek(offset)
                hasher.update(handle.read(CHUNK))
    return PREFIX + hasher.hexdigest()[:32]


# Timing profiles require every byte, not the fast sampled library identity.
EXACT_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
EXACT_BLOCK = 1024 * 1024


def valid_exact_key(value: object) -> str | None:
    return value if isinstance(value, str) and EXACT_PATTERN.fullmatch(value) else None


def exact_hash(path: str | os.PathLike[str], *, scope: task_runtime.Scope | None = None) -> str:
    """Worker-only full-file SHA-256; never reuse a partial or changing recording.

    Caller must resolve authorised media first. Descriptor and path metadata
    are checked before and after streaming; this detects ordinary replacement
    or concurrent edits, not an adversarially mutable filesystem.
    """
    import stat

    def identity(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def same_file(path_info, handle_info):
        # Windows gives a path's creation time but an open file's change time as st_ctime.
        fields = 4 if os.name == "nt" else 5
        return identity(path_info)[:fields] == identity(handle_info)[:fields]

    if scope is not None:
        scope.check()
    before = os.stat(path)
    if not stat.S_ISREG(before.st_mode):
        raise OSError("Exact identity requires a regular file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not same_file(before, opened):
            raise OSError("Recording changed before hashing")
        digest = hashlib.sha256()
        remaining = opened.st_size
        while remaining:
            if scope is not None:
                scope.check()
            block = handle.read(min(EXACT_BLOCK, remaining))
            if not block:
                raise OSError("Recording shortened during hashing")
            digest.update(block)
            remaining -= len(block)
        if scope is not None:
            scope.check()
        if handle.read(1) or identity(os.fstat(handle.fileno())) != identity(opened):
            raise OSError("Recording changed during hashing")
        if not same_file(os.stat(path), opened):
            raise OSError("Recording replaced during hashing")
    return "sha256:" + digest.hexdigest()


KEY_PATTERN = re.compile(r"qh:[0-9a-f]{32}")


def valid_key(value: object) -> str | None:
    return value if isinstance(value, str) and KEY_PATTERN.fullmatch(value) else None


class KeyCache:
    """Non-blocking path -> content key lookups.

    ``get`` never reads media on the caller's thread (GTK's): it answers from a
    stat-validated cache, or returns None and hashes once on a background
    worker so the *next* call has the key. Bounded, thread-safe, and any read
    error simply means "no key yet".
    """

    def __init__(self, hasher=quick_hash, limit: int = 512) -> None:
        self._hasher, self._limit = hasher, limit
        self._cache: OrderedDict[str, tuple[tuple[int, int], str]] = OrderedDict()
        self._pending: dict[str, task_runtime.Scope] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._runtime = task_runtime.shared()

    @staticmethod
    def _identity(path: str) -> tuple[int, int] | None:
        try:
            info = os.stat(path)
        except OSError:
            return None
        return info.st_size, info.st_mtime_ns

    def get(self, path: str | os.PathLike[str]) -> str | None:
        name = os.fspath(path)
        ident = self._identity(name)
        if ident is None:
            return None
        with self._lock:
            hit = self._cache.get(name)
            if hit and hit[0] == ident:
                self._cache.move_to_end(name)
                return hit[1]
            if name in self._pending or self._closed:
                return None
            scope = self._runtime.scope(deadline=120.0)
            self._pending[name] = scope
            future = self._runtime.submit(
                "disk", scope, lambda _scope: self._compute(name, ident))
            if future is None:
                self._pending.pop(name, None)
                scope.cancel()
                return None

        def finished(_future):
            with self._lock:
                pending_scope = self._pending.pop(name, None)
            if pending_scope is not None:
                pending_scope.cancel()

        future.add_done_callback(finished)
        return None

    def close(self) -> None:
        """Stop the background hasher (application exit); later ``get`` calls just miss."""
        with self._lock:
            self._closed = True
            scopes = tuple(self._pending.values())
        for scope in scopes:
            scope.cancel()

    def _compute(self, name: str, ident: tuple[int, int]) -> None:
        try:
            key = self._hasher(name)
        except OSError:
            key = None
        with self._lock:
            if key is not None and not self._closed and self._identity(name) == ident:
                self._cache[name] = (ident, key)
                self._cache.move_to_end(name)
                while len(self._cache) > self._limit:
                    self._cache.popitem(last=False)

    def wait(self) -> None:
        """Block until queued hashing is done (tests and shutdown only)."""
        with self._lock:
            scopes = tuple(self._pending.values())
        # Tests only use this after get() has scheduled work; wait for its owner
        # bookkeeping to drain without blocking an unrelated shared runtime pool.
        while scopes:
            with self._lock:
                scopes = tuple(self._pending.values())
            if scopes:
                scopes[0].wait(0.01)


KEYS = KeyCache()
