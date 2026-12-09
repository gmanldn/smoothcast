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

    def request(self, source, generation, kind, *, retry=False):
        """Nonblocking status: verifying, pending, ready, busy, failed, stale, closed."""
        key = self._identity(source, generation, kind)
        if not RenditionCache._current(key[0], generation):
            return "stale"
        with self._lock:
            if self._closed:
                return "closed"
            if key in self._receipts:
                digest = self._receipts[key]
                self._receipts.move_to_end(key)
                if digest is not None:
                    return self._cache.request(key[0], generation, digest, kind, retry=retry)
                if not retry:
                    return "failed"
            if self._pending is not None:
                return "verifying" if self._pending == key else "busy"
            self._receipts.pop(key, None)
            self._pending = key
            thread = threading.Thread(target=self._work, args=(key,),
                                      name="sc-local-verify", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                self._pending = None
                return "busy"
            return "verifying"

    def _work(self, key):
        source, generation, kind = key
        digest = None
        try:
            candidate = self._verify(source, generation, cancelled=self._cancel.is_set)
            worker.rendition_key(candidate, kind)  # strict full digest syntax
            if RenditionCache._current(source, generation):
                digest = candidate
        except Exception:  # noqa: BLE001 - worker failures release admission
            pass
        finally:
            with self._lock:
                self._pending = None
                if not self._closed:
                    self._receipts[key] = digest
                    while len(self._receipts) > self._capacity:
                        self._receipts.popitem(last=False)

    @contextmanager
    def lease(self, source, generation, kind):
        """Ready-only serving lease; never hash, encode or trust a caller digest."""
        key = self._identity(source, generation, kind)
        with self._lock:
            digest = None if self._closed else self._receipts.get(key)
            if digest is not None:
                self._receipts.move_to_end(key)
        if digest is None:
            yield None
            return
        with self._cache.lease(key[0], generation, digest, kind) as hit:
            yield hit

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel.set()
            self._receipts.clear()
        self._cache.close()
