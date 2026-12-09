"""Process-local, bounded rendition cache and serving leases (#5032).

Only trusted callers with freshly authorized queue sources and verified full
content digests may request or lease a rendition. No client paths, HTTP routes,
receiver actions or cross-process cache reuse. All preparation is off-thread.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import shutil
import tempfile
import threading

import error_log
import task_runtime

import cache_privacy
import portal_local_rendition as worker
import portal_media


@dataclass
class _Entry:
    path: Path
    generation: str
    size: int
    leases: int = 0


class RenditionCache:
    """One preparation at a time; reserve its entire worst-case disk budget."""

    def __init__(self, directory, *, budget=4 * 1024**3, job_bytes=worker.MAX_BYTES,
                 max_entries=8, prepare=worker.prepare, disk_usage=shutil.disk_usage):
        if (type(budget) is not int or type(job_bytes) is not int
                or not 2 * 1024**2 <= job_bytes <= worker.MAX_BYTES
                or budget < job_bytes or type(max_entries) is not int or max_entries < 1):
            raise ValueError("invalid rendition cache limits")
        directory = Path(directory)
        if not directory.is_absolute() or directory.is_symlink():
            raise ValueError("private absolute cache directory required")
        cache_privacy.ensure_private_directory(directory)
        self._root = Path(tempfile.mkdtemp(prefix="renditions-", dir=directory))
        self._budget, self._job_bytes, self._max_entries = budget, job_bytes, max_entries
        self._prepare = prepare
        self._disk_usage = disk_usage
        self._lock = threading.Lock()
        self._entries = OrderedDict()
        self._failed = OrderedDict()
        self._pending = None
        self._cancel = threading.Event()
        self._closed = False

    @staticmethod
    def _current(source, generation):
        try:
            return worker._generation(Path(source)) == generation
        except (OSError, portal_media.MediaError):
            return False

    def _delete(self, key):
        entry = self._entries[key]
        if entry.leases:
            return False
        try:
            shutil.rmtree(entry.path.parent)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        del self._entries[key]
        return True

    def _room(self):
        for key in list(self._entries):
            if (len(self._entries) < self._max_entries
                    and sum(e.size for e in self._entries.values()) + self._job_bytes <= self._budget):
                break
            self._delete(key)
        return (len(self._entries) < self._max_entries
                and sum(e.size for e in self._entries.values()) + self._job_bytes <= self._budget)

    def _storage_available(self):
        """A storage failure may retry only once capacity is positively back (#5144)."""
        try:
            return self._disk_usage(self._root).free >= self._job_bytes + worker.MIN_FREE
        except OSError:
            return False

    def request(self, source, generation, digest, kind, *, retry=False, route=None):
        """Nonblocking admission for a verified source and server-selected profile.

        Remux routes must be derived from trusted, generation-bound probe facts,
        not constructed from client-supplied stream indexes.
        """
        key = worker.rendition_key(digest, kind, route=route)
        if not self._current(source, generation):
            return "stale"
        with self._lock:
            if self._closed:
                return "closed"
            hit = self._entries.get(key)
            if hit is not None:
                if self._current(hit.path, hit.generation):
                    self._entries.move_to_end(key)
                    return "ready"
                if not self._delete(key):
                    return "busy"
            if self._pending is not None:
                return "pending" if self._pending == key else "busy"
            reason = self._failed.get(key)
            if reason is not None and not retry:
                if reason == "storage" and self._storage_available():
                    del self._failed[key]  # capacity is back; allow this one attempt
                else:
                    return "storage" if reason == "storage" else "failed"
            if not self._room():
                return "busy"
            self._failed.pop(key, None)
            self._pending = key
            try:
                runtime = task_runtime.shared()
                scope = runtime.scope(deadline=worker.MAX_SECONDS)
                thread = runtime.spawn_daemon("local-rendition", scope,
                                              lambda job_scope: self._work(key, Path(source), generation, kind, job_scope, route),
                                              run_after_cancel=True)
                if thread is None:
                    raise RuntimeError("runtime unavailable")
            except RuntimeError:
                self._pending = None
                return "busy"
            return "pending"

    def _work(self, key, source, generation, kind, scope, route=None):
        path = None
        entry = None
        failure = "media"
        def cancelled():
            return self._cancel.is_set() or scope.cancelled

        try:
            if cancelled():
                return
            options = {"route": route} if route is not None else {}
            path = self._prepare(source, self._root, kind, generation,
                                 cancelled=cancelled, max_bytes=self._job_bytes, **options)
            # Only publish completed output in the worker's private job dir.
            if (path.parent.parent != self._root or path.parent.is_symlink()
                    or path.is_symlink() or path.name != "media.mp4"):
                raise ValueError("invalid rendition output")
            size = path.stat().st_size
            if not cancelled() and 0 < size <= self._job_bytes and self._current(source, generation):
                entry = _Entry(path, worker._generation(path), size)
        except Exception as exc:  # noqa: BLE001 - worker failure releases admission
            failure = "storage" if worker.storage_exhaustion(exc) else "media"
            if not cancelled():
                error_log.log_throttled("local-rendition", "Local rendition preparation failed",
                                        code="runtime.background_job_failed")
        finally:
            with self._lock:
                if entry is not None and not self._closed and not cancelled():
                    self._entries[key] = entry
                else:
                    if path is not None and path.parent.parent == self._root:
                        shutil.rmtree(path.parent, ignore_errors=True)
                    if not self._closed:
                        self._failed[key] = failure
                        while len(self._failed) > self._max_entries:
                            self._failed.popitem(last=False)
                self._pending = None
                self._finish_close()

    @contextmanager
    def lease(self, source, generation, digest, kind, *, route=None):
        """Hold a prepared path against eviction for one authorized range read.

        Caller must still check current room access on every read and use the
        returned output generation with the hardened ranged-file sender.
        """
        key = worker.rendition_key(digest, kind, route=route)
        entry = None
        if self._current(source, generation):
            with self._lock:
                candidate = self._entries.get(key)
                if (not self._closed and candidate is not None
                        and self._current(candidate.path, candidate.generation)):
                    entry = candidate
                    entry.leases += 1
                    self._entries.move_to_end(key)
        try:
            yield (entry.path, entry.generation) if entry is not None else None
        finally:
            if entry is not None:
                with self._lock:
                    entry.leases -= 1
                    self._finish_close()

    def _finish_close(self):
        if not self._closed:
            return
        for key in list(self._entries):
            self._delete(key)
        if not self._entries and self._pending is None:
            try:
                self._root.rmdir()
            except OSError:
                pass

    def close(self):
        """Cancel conversion and discard unleased entries; active reads finish."""
        with self._lock:
            self._closed = True
            self._cancel.set()
            self._finish_close()
