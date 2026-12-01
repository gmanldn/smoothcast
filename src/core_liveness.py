"""Always-up core liveness heartbeat, independent of the GTK main loop (#1993).

The desktop's "not responding / crashed" verdict is decided by the GUI event
loop (the Windows message pump, the macOS AppKit run loop, X11/Wayland
``_NET_WM_PING``), not by a background thread. When the GTK loop stalls, the
process looks dead even though the small control core (#1232) is still running,
so monitors fall back to a force-kill or restart. This module keeps a liveness
heartbeat that is always current and independent of the GTK loop, so a GUI stall
is classified as "core alive, GUI busy" instead of "process crashed".

It is deliberately tiny and rugged: one daemon thread that only reads its own
lock and a monotonic clock, never imports GTK, never opens a socket and never
raises. Nothing the GUI, mesh, portal or disk does can age the core heartbeat -
the in-memory tick is authoritative and publishing to disk is best-effort.
An optional, bounded, atomic, owner-only heartbeat file lets an out-of-process
supervisor (the #1232/#692 direction) read the same liveness.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Callable

import paths
import task_runtime

INTERVAL_S = 1.0
JOIN_TIMEOUT_S = 2.0
# A core heartbeat older than this many seconds is not alive.
STALE_AFTER_S = 5.0
MAX_BYTES = 512
HEARTBEAT_NAME = "core-liveness.json"


class CoreLiveness:
    """One small daemon thread that advances a monotonic liveness heartbeat."""

    def __init__(self, *, interval_s: float = INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 heartbeat_path: Path | None = None,
                 stale_after_s: float = STALE_AFTER_S) -> None:
        self._interval = max(0.1, float(interval_s))
        self._clock = clock
        self._wall = wall
        self._heartbeat_path = Path(heartbeat_path) if heartbeat_path is not None else None
        self._stale_after = max(self._interval, float(stale_after_s))
        self.epoch = secrets.token_hex(4)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._seq = 0
        self._started_mono = 0.0
        self._started_wall = 0.0
        self._last_beat = 0.0
        self._gui_last: float | None = None
        self._scope: task_runtime.Scope | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> "CoreLiveness":
        """Begin the heartbeat thread; safe to call more than once."""
        if self.running:
            return self
        try:
            now, wall = self._clock(), self._wall()
        except Exception:  # noqa: BLE001 - a broken clock must not stop startup
            now, wall = 0.0, 0.0
        self._stop.clear()
        self._started_mono = now
        self._started_wall = wall
        self._last_beat = now
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        self._thread = runtime.spawn_daemon(
            "core-liveness", self._scope, self._scoped_loop,
            thread_name="smoothcast-core-liveness")
        if self._thread is None:
            # The shared runtime was already closed (e.g. after shutdown); a
            # plain daemon thread keeps the heartbeat independent of every
            # other subsystem.
            self._scope.cancel()
            self._scope = None
            self._thread = threading.Thread(
                target=self._loop, name="smoothcast-core-liveness", daemon=True)
            self._thread.start()
        self._write_file()
        return self

    def stop(self) -> None:
        """Stop the heartbeat; never raises, safe to call repeatedly."""
        self._stop.set()
        if self._scope is not None:
            self._scope.cancel()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(JOIN_TIMEOUT_S)
            except (RuntimeError, ValueError):
                pass
        if thread is not None and not thread.is_alive():
            self._thread = None
        self._remove_file()

    @property
    def running(self) -> bool:
        thread = self._thread
        return not self._stop.is_set() and thread is not None and thread.is_alive()

    # -- read -----------------------------------------------------------------
    def beat_gui(self, now: float | None = None) -> None:
        """Record a beat from the GTK loop; optional and never raises."""
        try:
            with self._lock:
                self._gui_last = self._clock() if now is None else float(now)
        except Exception:  # noqa: BLE001 - a beat hook must never break the loop
            pass

    def snapshot(self) -> dict[str, object]:
        """A detached liveness view; the in-memory heartbeat is authoritative."""
        with self._lock:
            now = self._clock()
            seq = self._seq
            started_mono = self._started_mono
            beat_age_ms = (max(0.0, now - self._last_beat) * 1000.0
                           if self._last_beat else None)
            gui_age_ms = (max(0.0, now - self._gui_last) * 1000.0
                          if self._gui_last is not None else None)
        running = self.running
        alive = (running and beat_age_ms is not None
                 and beat_age_ms <= self._stale_after * 1000.0)
        return {
            "alive": alive,
            "epoch": self.epoch,
            "seq": seq,
            "uptime_s": int(max(0.0, now - started_mono)) if started_mono else 0,
            "beat_age_ms": round(beat_age_ms, 1) if beat_age_ms is not None else None,
            "gui_age_ms": round(gui_age_ms, 1) if gui_age_ms is not None else None,
            "interval_s": self._interval,
        }

    def alive(self) -> bool:
        return bool(self.snapshot()["alive"])

    # -- internals ------------------------------------------------------------
    def _scoped_loop(self, scope: task_runtime.Scope) -> None:
        while not self._stop.wait(self._interval):
            if scope.cancelled:
                return
            self._tick()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self._tick()

    def _tick(self) -> None:
        """Advance the heartbeat, then best-effort publish it. Never raises."""
        try:
            now = self._clock()
            with self._lock:
                self._seq += 1
                self._last_beat = now
        except Exception:  # noqa: BLE001 - the heartbeat thread must never die
            return
        self._write_file()

    def _payload(self) -> dict[str, object]:
        with self._lock:
            seq = self._seq
        return {
            "epoch": self.epoch,
            "pid": os.getpid(),
            "seq": seq,
            "at": self._wall(),
            "started": self._started_wall,
            "interval_s": self._interval,
        }

    def _write_file(self) -> None:
        """Best-effort atomic publish; a disk fault must never age the heartbeat."""
        path = self._heartbeat_path
        if path is None:
            return
        try:
            data = json.dumps(self._payload(), sort_keys=True).encode("utf-8")
            if len(data) > MAX_BYTES:
                return
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                with os.fdopen(os.open(tmp, flags, 0o600), "wb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - publishing is best-effort, liveness is not
            pass

    def _remove_file(self) -> None:
        if self._heartbeat_path is None:
            return
        try:
            self._heartbeat_path.unlink(missing_ok=True)
        except OSError:
            pass


# -- process-wide singleton (mirrors jank_watchdog / sc_core) -----------------
_CURRENT: "CoreLiveness | None" = None
_CURRENT_LOCK = threading.Lock()


def current() -> "CoreLiveness | None":
    return _CURRENT


def start(*, heartbeat_path: Path | None = None,
          interval_s: float = INTERVAL_S) -> "CoreLiveness":
    """Attach one process-wide heartbeat; repeated starts keep the live one."""
    global _CURRENT
    with _CURRENT_LOCK:
        if _CURRENT is not None and _CURRENT.running:
            return _CURRENT
        core = CoreLiveness(heartbeat_path=heartbeat_path, interval_s=interval_s)
        _CURRENT = core
        return core.start()


def stop() -> None:
    """Stop the process-wide heartbeat; retain it only on uncertain retirement."""
    global _CURRENT
    with _CURRENT_LOCK:
        core = _CURRENT
        if core is not None:
            try:
                core.stop()
            except Exception:  # noqa: BLE001 - retain the owner on an uncertain stop
                return
            if core.running:
                return
        _CURRENT = None


def snapshot() -> dict[str, object] | None:
    """Latest liveness view, or None when the heartbeat is not running."""
    core = _CURRENT
    if core is None:
        return None
    try:
        return core.snapshot()
    except Exception:  # noqa: BLE001 - the liveness read is optional
        return None


def beat_gui(now: float | None = None) -> None:
    """Post a beat from the GTK loop to the running heartbeat, if any."""
    core = _CURRENT
    if core is not None:
        core.beat_gui(now)


def default_heartbeat_path() -> Path:
    """The per-user runtime path an out-of-process supervisor reads."""
    return paths.runtime_dir() / HEARTBEAT_NAME


# -- reading the published file (an external supervisor uses these) ----------
def read_heartbeat(path: Path) -> dict[str, object] | None:
    """The parsed heartbeat file, or None when absent, oversize or malformed."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    if len(raw) > MAX_BYTES:
        return None
    try:
        beat = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return beat if isinstance(beat, dict) else None


def heartbeat_age_ms(beat: dict[str, object] | None, now_wall: float) -> float | None:
    """Milliseconds since the published beat, or None when it is unreadable."""
    at = beat.get("at") if isinstance(beat, dict) else None
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    return max(0.0, (float(now_wall) - float(at)) * 1000.0)


def file_alive(path: Path, *, now_wall: float,
               stale_after_s: float = STALE_AFTER_S) -> bool:
    """True when the published heartbeat is present and fresh; stale is not alive."""
    age = heartbeat_age_ms(read_heartbeat(path), now_wall)
    return age is not None and age <= max(0.0, float(stale_after_s)) * 1000.0


__all__ = [
    "CoreLiveness", "HEARTBEAT_NAME", "INTERVAL_S", "MAX_BYTES", "STALE_AFTER_S",
    "beat_gui", "current", "default_heartbeat_path", "file_alive",
    "heartbeat_age_ms", "read_heartbeat", "snapshot", "start", "stop",
]
