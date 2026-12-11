"""GTK-free publication of detached room status for HTTP readers."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import threading
import time
from typing import Callable


_ATOMS = frozenset({str, int, float, bool, type(None)})


def _clone(value):
    kind = type(value)
    if kind in _ATOMS:
        return value
    if kind is dict:
        return {key: _clone(item) for key, item in value.items()}
    if kind is list:
        return [_clone(item) for item in value]
    return deepcopy(value)  # tuples, sets, subclasses and custom objects keep full semantics


def _detach(state):
    """Independent copy of a status tree; JSON-shaped trees skip the generic deepcopy walk."""
    try:
        return _clone(state)
    except RecursionError:  # a cyclic tree: deepcopy's memo handles it
        return deepcopy(state)


@dataclass(frozen=True)
class _Published:
    version: int
    at: float
    state: dict


class PublishedStatus:
    """Atomic immutable-by-contract status value with monotonic age metadata.

    ``publish`` detaches the GTK-owned tree. ``read`` returns a fresh mutable
    copy for HTTP response enrichment, so no reader can change the published
    value or any other reader's result.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        # #4000: room event streams wait here so a new revision is pushed at once.
        self._changed = threading.Condition(self._lock)
        self._version = 0
        self._current: _Published | None = None

    def publish(self, state: dict) -> int:
        with self._lock:
            current = self._current
            if current is not None and current.state == state:
                # Identical GTK snapshots are heartbeats, not new state
                # revisions. Refresh their age without copying a tree or
                # advancing the version observed by room clients.
                self._current = _Published(current.version, self._clock(), current.state)
                return current.version

        # Prepare potentially large snapshots without holding up readers.
        detached = _detach(state)
        with self._lock:
            current = self._current
            if current is not None and current.state == state:
                # Another publisher may have installed this state while the
                # detached copy was being prepared.
                self._current = _Published(current.version, self._clock(), current.state)
                return current.version
            self._version += 1
            current = _Published(self._version, self._clock(), detached)
            self._current = current
            self._changed.notify_all()
            return current.version

    def peek(self) -> tuple[int, dict] | None:
        """(version, state) WITHOUT copying. Read-only: callers must not mutate the tree."""
        with self._lock:
            current = self._current
        return None if current is None else (current.version, current.state)

    def wait_newer(self, version: int, timeout: float) -> int:
        """Block until a revision newer than ``version`` is published, or ``timeout``
        elapses; returns the current revision. Heartbeat republishes do not wake."""
        with self._changed:
            self._changed.wait_for(lambda: self._version != version, timeout=max(0.0, timeout))
            return self._version

    def read(self) -> dict | None:
        with self._lock:
            current = self._current
        if current is None:
            return None
        result = _detach(current.state)
        result["snapshot_version"] = current.version
        result["snapshot_age_ms"] = max(0, int((self._clock() - current.at) * 1000))
        return result
