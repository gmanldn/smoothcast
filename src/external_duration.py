"""Bounded, single-flight resolution of observational external-stream duration.

Coordination only: the provider lookup and the worker that runs it are injected,
so this module performs no network or provider I/O and is fully headless-testable.
Every result is bound to the requesting media identity and observation
``generation`` so a late completion can never attach to a different stream.

Wiring (the app supplies both collaborators):

    from task_runtime import shared
    resolver = DurationResolver(lookup, runtime_starter(shared()))

``lookup(video_id)`` returns a :class:`playback_state.ExternalDuration` or None;
``start(fn)`` runs ``fn`` off the control thread (the bounded task runtime).
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable

from playback_state import ExternalDuration

DEFAULT_TTL = 6 * 3600.0
DEFAULT_NEGATIVE_TTL = 300.0
DEFAULT_MAX_ENTRIES = 64
DEFAULT_MAX_INFLIGHT = 4

Lookup = Callable[..., "ExternalDuration | None"]
Start = Callable[[Callable[[], None]], bool | None]
Clock = Callable[[], float]


@dataclass
class _Entry:
    generation: int
    result: ExternalDuration | None
    expires: float
    inflight: bool
    misses: int = 0


class DurationResolver:
    """Single-flight, bounded, generation-fenced cache over an injected lookup."""

    def __init__(self, lookup: Lookup, start: Start, *, clock: Clock = time.monotonic,
                 ttl: float = DEFAULT_TTL, negative_ttl: float = DEFAULT_NEGATIVE_TTL,
                 negative_ttl_max: float | None = None,
                 max_entries: int = DEFAULT_MAX_ENTRIES,
                 max_inflight: int = DEFAULT_MAX_INFLIGHT,
                 generation_aware: bool = False,
                 result_ttl: Callable[[ExternalDuration], float | None] | None = None) -> None:
        if not callable(lookup) or not callable(start):
            raise TypeError("lookup and start must be callable")
        self._lookup = lookup
        self._generation_aware = generation_aware
        self._start = start
        self._clock = clock
        self._ttl = max(0.0, float(ttl))
        self._result_ttl = result_ttl
        self._negative_ttl = max(0.0, float(negative_ttl))
        self._negative_ttl_max = (self._negative_ttl if negative_ttl_max is None else
                                  max(self._negative_ttl, float(negative_ttl_max)))
        self._max_entries = max(1, int(max_entries))
        self._max_inflight = max(1, int(max_inflight))
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        # Count actual running work, including superseded generations.
        self._running: set[tuple[str, int]] = set()

    def get(self, identity: str, generation: int) -> ExternalDuration | None:
        """Fresh provider result for *this* identity and generation, else None."""
        if not identity or type(generation) is not int:
            return None
        now = self._clock()
        with self._lock:
            entry = self._entries.get(identity)
            if entry is None or entry.inflight or entry.generation != generation:
                return None
            if entry.expires <= now:
                # Keep expired misses until the next attempt to retain backoff.
                if entry.result is not None:
                    self._entries.pop(identity, None)
                return None
            return entry.result

    def request(self, identity: str, generation: int) -> bool:
        """Start at most one lookup per identity/generation; True when started.

        A newer generation supersedes an in-flight lookup for the same identity,
        and the superseded completion is dropped when it arrives. Concurrent
        lookups across identities are capped by ``max_inflight``.
        """
        if not identity or type(generation) is not int:
            return False
        now = self._clock()
        with self._lock:
            entry = self._entries.get(identity)
            if entry is not None and entry.generation == generation and (
                    entry.inflight or entry.expires > now):
                return False
            key = (identity, generation)
            if key in self._running or len(self._running) >= min(self._max_inflight, self._max_entries):
                return False
            misses = entry.misses if entry is not None and entry.generation == generation else 0
            self._running.add(key)
            self._entries[identity] = _Entry(generation=generation, result=None,
                                             expires=now + self._ttl, inflight=True, misses=misses)
            self._trim_locked(now)
        try:
            admitted = self._start(lambda: self._finish(identity, generation))
            if admitted is False:
                raise RuntimeError("duration worker unavailable")
        except Exception:  # noqa: BLE001 - worker admission failure must only back off, never raise to the caller
            with self._lock:
                self._running.discard((identity, generation))
                current = self._entries.get(identity)
                if current is not None and current.generation == generation and current.inflight:
                    self._miss(current, self._clock())
            return False
        return True

    def _finish(self, identity: str, generation: int) -> None:
        try:
            result = (self._lookup(identity, generation) if self._generation_aware
                      else self._lookup(identity))
        except Exception:  # noqa: BLE001 - a provider failure is a negative result, never a crashed worker
            result = None
        if result is not None and (getattr(result, "video_id", None) != identity
                                   or getattr(result, "generation", None) != generation):
            result = None  # a provider must never relabel another stream or epoch
        ttl = self._ttl
        if result is not None and self._result_ttl is not None:
            try:
                cap = self._result_ttl(result)
                if cap is not None:
                    if not math.isfinite(cap) or cap <= 0:
                        result = None
                    else:
                        ttl = min(ttl, cap)
            except Exception:  # noqa: BLE001 - policy failure must release the worker slot
                result = None
        now = self._clock()
        with self._lock:
            self._running.discard((identity, generation))
            entry = self._entries.get(identity)
            if entry is None or entry.generation != generation:
                return  # a newer generation superseded this lookup; drop the result
            if result is None:
                self._miss(entry, now)
            else:
                entry.result = result
                entry.inflight = False
                entry.misses = 0
                entry.expires = now + ttl
            self._trim_locked(now)

    def _miss(self, entry: _Entry, now: float) -> None:
        # First recovery is quick; persistent provider outages or unavailable
        # titles back off without launching a lookup at every receiver poll.
        delay = min(self._negative_ttl_max, self._negative_ttl * 2 ** min(entry.misses, 20))
        entry.misses = min(entry.misses + 1, 20)
        entry.result = None
        entry.inflight = False
        entry.expires = now + delay

    def _trim_locked(self, now: float) -> None:
        if len(self._entries) <= self._max_entries:
            return
        for key in [k for k, e in self._entries.items() if not e.inflight and e.expires <= now]:
            self._entries.pop(key, None)
        while len(self._entries) > self._max_entries:
            candidates = [(e.expires, k) for k, e in self._entries.items() if not e.inflight]
            if not candidates:
                break
            self._entries.pop(min(candidates)[1], None)


def runtime_starter(runtime, work_class: str = "network") -> Start:
    """Adapt the bounded task runtime into a resolver ``start`` callable.

    The lookup runs off the control thread on the runtime's ``work_class`` pool,
    so provider latency never blocks the GTK or mesh-urgent threads.
    """
    def start(fn: Callable[[], None]) -> bool:
        scope = runtime.scope()
        return runtime.submit(work_class, scope, lambda _scope: fn()) is not None
    return start
