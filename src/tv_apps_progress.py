"""What one person has watched, kept from an app's position reports.

The rules are the reference server's, measured: under 5 % means start again, over 90 % means
watched, and something shorter than five minutes never keeps a place. Reports can come many times
a second, so a place is written at most every ``WRITE_EVERY`` seconds while playing and at once
when the film pauses, stops or its app disappears.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import tv_apps_store

TICKS = 10_000_000
MIN_SHARE, MAX_SHARE, MIN_LENGTH = 0.05, 0.90, 300.0
WRITE_EVERY = 10.0                              # with an app's own ten seconds, a power cut loses under fifteen


def iso(at: float | None) -> str:
    if at is None:
        return "0001-01-01T00:00:00.0000000Z"
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def settle(seconds: float, duration: float) -> dict[str, Any]:
    """The saved fields that change when a film of ``duration`` is left at ``seconds``."""
    if duration <= 0:                           # length unknown: only the place itself is certain
        return {"position": seconds}
    if seconds < duration * MIN_SHARE:
        return {"position": 0.0}
    if seconds > duration * MAX_SHARE or duration < MIN_LENGTH:
        return {"position": 0.0, "played": True}
    return {"position": seconds}


class Places:
    """Positions on their way to the store. Safe from any thread."""

    def __init__(self, store: tv_apps_store.Store, *, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], float] = time.time) -> None:
        self._store, self._clock, self._now = store, clock, now
        self._lock = threading.Lock()
        self._waiting: dict[tuple[str, str], dict[str, Any]] = {}
        self._written: dict[tuple[str, str], float] = {}

    def started(self, uid: str, item: str) -> None:
        with self._lock:
            play = self._store.play(uid, item)
            self._store.update_play(uid, item, count=play.count + 1, last=self._now())
            self._written[(uid, item)] = self._clock()

    def moved(self, uid: str, item: str, changes: dict[str, Any], *, at_once: bool = False) -> None:
        key = (uid, item)
        with self._lock:
            self._waiting[key] = {**self._waiting.get(key, {}), **changes, "last": self._now()}
            if at_once or self._clock() - self._written.get(key, float("-inf")) >= WRITE_EVERY:
                self._write(key)

    def finished(self, uid: str, item: str) -> None:
        """Stopped without saying where: the reference server counts that as watched, once more."""
        with self._lock:
            self._waiting.pop((uid, item), None)
            play = self._store.play(uid, item)
            self._store.update_play(uid, item, position=0.0, played=True, count=play.count + 1, last=self._now())

    def flush(self, *, everything: bool = False) -> None:
        with self._lock:
            now = self._clock()
            for key in list(self._waiting):
                if everything or now - self._written.get(key, float("-inf")) >= WRITE_EVERY:
                    self._write(key)
            for key in [k for k, at in self._written.items() if k not in self._waiting and now - at > WRITE_EVERY]:
                del self._written[key]          # an old time says the same as none

    def _write(self, key: tuple[str, str]) -> None:
        self._store.update_play(*key, **self._waiting[key])     # still waiting if this raises
        del self._waiting[key]
        self._written[key] = self._clock()
