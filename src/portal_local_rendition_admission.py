"""Bounded asynchronous source verification before rendition cache admission.

Internal service for the authenticated local preview route. Callers must
resolve complete media from the current owner on every request/lease. Never
accept a client-provided digest or return a filesystem path to the browser.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
import threading

import error_log
import task_runtime

import portal_local_rendition as worker
from portal_local_rendition_cache import RenditionCache


class RenditionAdmission:
    """One full-file verification at a time, with bounded generation receipts."""

    def __init__(self, directory, *, max_identities=64, verify=worker.verified_digest,
                 cache_factory=RenditionCache):
        if type(max_identities) is not int or not 1 <= max_identities <= 256:
            raise ValueError("invalid verification capacity")
        self._cache = cache_factory(directory)
        self._verify = verify
        self._capacity = max_identities
        self._lock = threading.Lock()
        self._receipts = OrderedDict()
        self._pending = None
        self._closed = False
        self._cancel = threading.Event()

    @staticmethod
    def _identity(source, generation, kind):
        source = Path(source)
        if (not source.is_absolute() or not isinstance(generation, str)
                or len(generation) != 64 or any(c not in "0123456789abcdef" for c in generation)
                or kind not in {"audio", "video"}):
            raise ValueError("invalid source identity")
        return source, generation, kind

    def request(self, source, generation, kind, *, retry=False, route=None):
        """Nonblocking admission; route is a trusted generation-bound remux plan.

        Full-source verification is shared across profiles, but output leases
        and failures are profile-specific. Never accept a client-built route.
        """
        key = self._identity(source, generation, kind)
        worker.rendition_key("0" * 64, kind, route=route)  # validate before scheduling work
        if not RenditionCache._current(key[0], generation):
            return "stale"
        with self._lock:
            if self._closed:
                return "closed"
            if key in self._receipts:
                digest = self._receipts[key]
                self._receipts.move_to_end(key)
                if digest is not None:
                    options = {"route": route} if route is not None else {}
                    return self._cache.request(key[0], generation, digest, kind, retry=retry, **options)
                if not retry:
                    return "failed"
            if self._pending is not None:
                return "verifying" if self._pending == key else "busy"
            self._receipts.pop(key, None)
            self._pending = key
            try:
                runtime = task_runtime.shared()
                scope = runtime.scope(deadline=120.0)
                thread = runtime.spawn_daemon("local-verify", scope,
                                              lambda job_scope: self._work(key, job_scope),
                                              run_after_cancel=True)
                if thread is None:
                    raise RuntimeError("runtime unavailable")
            except RuntimeError:
                self._pending = None
                return "busy"
            return "verifying"

    def _work(self, key, scope):
        source, generation, kind = key
        digest = None
        def cancelled():
            return self._cancel.is_set() or scope.cancelled

        try:
            if cancelled():
                return
            candidate = self._verify(source, generation, cancelled=cancelled)
            worker.rendition_key(candidate, kind)  # strict full digest syntax
            if not cancelled() and RenditionCache._current(source, generation):
                digest = candidate
        except Exception:  # noqa: BLE001 - worker failure releases admission
            if not cancelled():
                error_log.log_throttled("local-verify", "Local media verification failed",
                                        code="runtime.background_job_failed")
        finally:
            with self._lock:
                self._pending = None
                if not self._closed:
                    self._receipts[key] = digest if not cancelled() else None
                    while len(self._receipts) > self._capacity:
                        self._receipts.popitem(last=False)

    @contextmanager
    def lease(self, source, generation, kind, *, route=None):
        """Ready-only serving lease; never hash, encode or trust a caller digest."""
        key = self._identity(source, generation, kind)
        worker.rendition_key("0" * 64, kind, route=route)
        with self._lock:
            digest = None if self._closed else self._receipts.get(key)
            if digest is not None:
                self._receipts.move_to_end(key)
        if digest is None:
            yield None
            return
        options = {"route": route} if route is not None else {}
        with self._cache.lease(key[0], generation, digest, kind, **options) as hit:
            yield hit

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel.set()
            self._receipts.clear()
        self._cache.close()
