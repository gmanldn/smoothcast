"""Always-current core liveness heartbeat independent of the GTK loop (#1993).

A desktop window manager decides "not responding" from the GUI event loop
(Windows message pump, macOS AppKit run loop, X11/Wayland ``_NET_WM_PING``).
When one GTK main-loop step stalls, the process looks dead even though the
small control core is healthy, so monitors fall back to force-kill and restart.
The core therefore publishes its own liveness beat that is always current and
independent of the GTK loop, so a stall is classified as "core alive, GUI busy"
instead of "process crashed".

:class:`CoreLiveness` runs one tiny daemon thread that only reads its own lock
and clock and advances a monotonic sequence. It imports no GTK, opens no
socket, touches no receiver and calls no GUI, mesh, portal or disk code before
the beat is recorded, so a wedged loop cannot age the core beat. A detached
snapshot reports ``alive``, ``seq``, ``uptime_s``, ``beat_age_ms``,
``interval_s`` and the optional ``gui_age_ms`` posted from the GTK loop.

For an out-of-process supervisor (the #1232/#692 direction) the current beat is
mirrored to a bounded, atomic, owner-only ``core-liveness.json`` in the
per-user state dir. The in-memory beat still advances every ``INTERVAL_S``, but
the mirror is rewritten at most once per ``MIRROR_INTERVAL_S`` (10 s) while
idle, so an idle daemon does not rename the file 86,400 times a day (#3626).
The record carries ``interval_s = MIRROR_INTERVAL_S`` so a reader derives the
30 s staleness window from the file itself. The mirror is a single small rename
and is never fsynced: a lost, torn or foreign mirror reads as not-alive while a
failed write can never stop the thread. ``gui_age_ms`` is the only value posted
by the GUI; it is optional and never required for the core beat.
"""
from __future__ import annotations

from collections.abc import Callable
import json
import math
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any

import paths
import store
import task_runtime

INTERVAL_S = 1.0           # seconds between beats
JOIN_TIMEOUT_S = 0.2       # short: shutdown plans give each step <= 0.4 s
STALE_INTERVALS = 3.0      # a beat older than three intervals is not alive
MIRROR_INTERVAL_S = 10.0   # disk mirror cadence; the in-memory beat stays at INTERVAL_S
FILE_NAME = "core-liveness.json"
FILE_SCHEMA = 1
MAX_FILE_BYTES = 512       # the fixed record is ~150 bytes; bound any read/write
MAX_SEQ = 2**31 - 1
MAX_AGE_MS = 86_400_000    # one day; keeps every reported age bounded
_STARTING = 0.0

_DEFAULT = object()


def _resolve_path(path: object) -> Path | None:
    """None disables the mirror; the sentinel resolves the per-user state file."""
    if path is None:
        return None
    if path is _DEFAULT:
        return paths.state_dir() / FILE_NAME
    return Path(str(path))


def _bounded(value: Any, limit: int = MAX_SEQ) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(number, limit))


def _age_ms(now: float, at: float | None) -> int | None:
    """Age in whole milliseconds, or None when nothing was recorded yet."""
    if at is None:
        return None
    return max(0, min(int((now - at) * 1000), MAX_AGE_MS))


class CoreLiveness:
    """Advance one monotonic core beat from a daemon thread, never raising.

    *clock* is monotonic (ages and uptime), *wall* is wall-clock time for the
    mirror record an out-of-process reader compares against its own clock.
    """

    def __init__(self, *, interval_s: float = INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 path: object = _DEFAULT,
                 on_error: Callable[[BaseException], None] | None = None) -> None:
        self._interval = max(0.01, float(interval_s))
        self._clock = clock
        self._wall = wall
        self._on_error = on_error
        self._path = _resolve_path(path)
        self._lock = threading.Lock()
        self._scope: task_runtime.Scope | None = None
        self._thread: threading.Thread | None = None
        self._directory_ready = False
        self._started_mono = _STARTING
        self._beat_at: float | None = None
        self._gui_at: float | None = None
        self._mirror_at: float | None = None
        self.epoch = secrets.token_hex(4)
        self.seq = 0
        self.errors = 0
        self.last_error = ""

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> "CoreLiveness":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._started_mono = self._now()
        self.beat()                                   # a first beat exists immediately
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        self._thread = runtime.spawn_daemon(
            "core-liveness", self._scope, self._loop,
            thread_name="smoothcast-core-liveness")
        if self._thread is None:
            self._scope.cancel()
            self._scope = None
        return self

    def stop(self) -> None:
        """Cancel the beat thread and join it briefly; never raises."""
        scope, self._scope = self._scope, None
        if scope is not None:
            scope.cancel()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(JOIN_TIMEOUT_S)
            except (RuntimeError, ValueError):
                pass
        if thread is not None and not thread.is_alive():
            self._thread = None

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    # -- read -----------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Detached liveness snapshot: never blocks on disk and never raises."""
        try:
            now = self._clock()
            with self._lock:
                beat_at, gui_at, seq = self._beat_at, self._gui_at, self.seq
        except Exception as exc:  # noqa: BLE001 - a reader must never raise either
            self._record_error(exc)
            return _not_alive("unavailable")
        stale_after = self._interval * STALE_INTERVALS
        alive = bool(self.running and beat_at is not None and now - beat_at <= stale_after)
        return {
            "alive": alive,
            "seq": _bounded(seq),
            "uptime_s": 0 if self._started_mono == _STARTING
            else max(0, min(int(now - self._started_mono), MAX_AGE_MS // 1000)),
            "beat_age_ms": _age_ms(now, beat_at),
            "interval_s": self._interval,
            "gui_age_ms": _age_ms(now, gui_at),
        }

    # -- write ----------------------------------------------------------------
    def beat(self, now: float | None = None) -> None:
        """Advance the core beat once. Never raises and never blocks on I/O first."""
        try:
            moment = self._now(now)
            with self._lock:
                self.seq = self.seq + 1 if self.seq < MAX_SEQ else 1
                self._beat_at = moment
        except Exception as exc:  # noqa: BLE001 - a bad tick must never end the thread
            self._record_error(exc)
            return
        try:
            self._publish()
        except Exception as exc:  # noqa: BLE001 - a mirror failure must never age the beat
            self._record_error(exc)

    def post_gui_beat(self, now: float | None = None) -> None:
        """Record one GTK main-loop beat (optional); never raises."""
        try:
            moment = self._now(now)
            with self._lock:
                self._gui_at = moment
        except Exception as exc:  # noqa: BLE001 - a GUI hook must never break the loop
            self._record_error(exc)

    # -- internals ------------------------------------------------------------
    def _now(self, value: float | None = None) -> float:
        return self._clock() if value is None else float(value)

    def _loop(self, scope: task_runtime.Scope) -> None:
        while not scope.cancelled:
            if scope.wait(self._interval):
                return
            self.beat()

    def _publish(self) -> None:
        """Best-effort atomic mirror of the current beat; never raises.

        The in-memory beat advances every ``INTERVAL_S``, but the disk mirror is
        rewritten at most once per ``MIRROR_INTERVAL_S`` while idle (#3626); a
        reader stays correct because the record carries that longer interval.
        """
        path = self._path
        if path is None:
            return
        now = self._clock()
        wall = self._wall()
        with self._lock:
            previous = self._mirror_at
            if previous is not None and now - previous < MIRROR_INTERVAL_S:
                return
            self._mirror_at = now
            record = {"schema": FILE_SCHEMA, "epoch": self.epoch, "seq": self.seq,
                      "at": float(wall), "interval_s": round(MIRROR_INTERVAL_S, 3),
                      "pid": os.getpid()}
        payload = json.dumps(record, separators=(",", ":"), sort_keys=True).encode("ascii")
        if len(payload) > MAX_FILE_BYTES:
            return
        try:
            if not self._directory_ready:
                paths.ensure_private(path.parent)
                self._directory_ready = True
            _replace_atomically(path, payload)
        except OSError as exc:  # a missing or unwritable state dir is not fatal
            self._record_error(exc)

    def _record_error(self, exc: BaseException) -> None:
        self.errors += 1
        self.last_error = f"{type(exc).__name__}: {exc}"[:200]
        if self._on_error is not None:
            try:
                self._on_error(exc)
            except Exception:  # noqa: BLE001 - an error callback must not raise
                pass


def _replace_atomically(path: Path, payload: bytes) -> None:
    """Write one bounded owner-only record and rename it over *path*."""
    # A heartbeat, mirrored at most every MIRROR_INTERVAL_S: atomic but not fsynced.
    store.replace_bytes(path, payload, durable=False)


def _not_alive(reason: str, *, seq: int = 0, interval_s: float = INTERVAL_S,
               age_ms: int | None = None) -> dict[str, Any]:
    """The explicit not-alive record every stale or missing read returns."""
    return {"alive": False, "seq": seq, "age_ms": age_ms,
            "interval_s": interval_s, "reason": reason}


def _load(path: Path) -> tuple[dict[str, Any] | None, str]:
    """Bounded read of one mirror record: (record, reason)."""
    try:
        if not path.exists():
            return None, "missing"
        with path.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            return None, "corrupt"
        record = json.loads(raw.decode("utf-8", "strict"))
    except (OSError, ValueError, RecursionError):
        return None, "corrupt"
    return (record, "ok") if isinstance(record, dict) else (None, "corrupt")


def read_beat(path: object = _DEFAULT, *, now: float | None = None) -> dict[str, Any]:
    """Validate the bounded mirror before treating it as a current heartbeat.

    Freshness is evidence of a recent publication, not proof of PID identity
    or authority to stop/restart a process.
    """
    try:
        target = _resolve_path(path)
        if target is None:
            return _not_alive("disabled")
        record, reason = _load(target)
        if record is None:
            return _not_alive(reason)
        schema, seq, pid, epoch = (record.get(k) for k in ("schema", "seq", "pid", "epoch"))
        if (type(schema) is not int or schema != FILE_SCHEMA
                or type(seq) is not int or not 1 <= seq <= MAX_SEQ
                or type(pid) is not int or pid <= 0
                or not isinstance(epoch, str) or len(epoch) != 8
                or any(c not in "0123456789abcdef" for c in epoch)):
            return _not_alive("corrupt")
        at, interval = record["at"], record["interval_s"]
        moment = time.time() if now is None else now
        if any(type(v) not in (int, float) or not math.isfinite(v)
               for v in (at, interval, moment)):
            return _not_alive("corrupt")
        if not 0.01 <= interval <= 3600.0:
            return _not_alive("corrupt")
        age = moment - at
        if not math.isfinite(age):
            return _not_alive("corrupt")
        # Clamp before multiplication/int conversion, even for huge finite ages.
        age_ms = int(min(max(age, 0.0), MAX_AGE_MS / 1000) * 1000)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return _not_alive("corrupt")
    if age < -1.0 or age > interval * STALE_INTERVALS:
        return _not_alive("stale", seq=seq, interval_s=interval, age_ms=age_ms)
    return {"alive": True, "seq": seq, "age_ms": age_ms,
            "interval_s": interval, "reason": "current"}


# -- process-global, mirroring jank_watchdog/sc_core -------------------------

_CURRENT: CoreLiveness | None = None
_LOCK = threading.Lock()


def start(**kwargs: Any) -> CoreLiveness:
    """Attach the process-wide beat; repeated starts retain the live instance."""
    global _CURRENT
    with _LOCK:
        current = _CURRENT
        if current is not None and current.running:
            return current
        instance = CoreLiveness(**kwargs).start()
        _CURRENT = instance
        return instance


def stop() -> None:
    """Retire the process-wide beat; idempotent and never raises."""
    global _CURRENT
    with _LOCK:
        instance, _CURRENT = _CURRENT, None
    if instance is not None:
        try:
            instance.stop()
        except Exception:  # noqa: BLE001 - shutdown must never fail on a heartbeat
            pass


def current() -> CoreLiveness | None:
    return _CURRENT


def snapshot() -> dict[str, Any]:
    """Process-wide liveness snapshot, or an explicit not-alive record."""
    instance = _CURRENT
    if instance is None:
        return _not_alive("not-running")
    return instance.snapshot()


def post_gui_beat(now: float | None = None) -> None:
    """Post one GTK main-loop beat to the process-wide instance, if any."""
    instance = _CURRENT
    if instance is not None:
        instance.post_gui_beat(now)


__all__ = ["CoreLiveness", "current", "post_gui_beat", "read_beat", "snapshot",
           "start", "stop"]