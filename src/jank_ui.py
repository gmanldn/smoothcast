"""GLib scheduling around the GTK-free jank detector (#442).

:class:`JankMonitor` posts the heartbeat from the GTK main loop and polls it from
a monitor thread, so the detector sees real main-loop gaps. The scheduling hooks
are injectable, which keeps the class unit-testable without GTK.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable, Protocol, cast

import error_log
import jank_watchdog
import stall_diagnostics
import task_runtime

BEAT_MS = 50
POLL_MS = 200
SMOKE_STALL_MS = 250.0
MAX_STACK_FRAMES = 40


class _Watchdog(Protocol):
    def beat(self) -> None: ...
    def poll(self) -> jank_watchdog.Stall | None: ...


def main_thread_stack() -> tuple[str, ...]:
    """A bounded, cheap view of the GTK main thread's current frames.

    Read from the monitor thread via ``sys._current_frames`` so the sample shows
    where the *main loop* was when it stalled, not where the monitor is. The
    watchdog scrubs the home prefix and opaque identifiers before it is stored.
    """
    frame = sys._current_frames().get(threading.main_thread().ident)
    frames: list[str] = []
    while frame is not None and len(frames) < MAX_STACK_FRAMES:
        code = frame.f_code
        frames.append(f"{os.path.basename(code.co_filename)}:{frame.f_lineno} in {code.co_name}")
        frame = frame.f_back
    return tuple(frames)


def log_stall(stall: jank_watchdog.Stall) -> None:
    """Record one detected stall: a bounded line plus an all-thread capture.

    The line names the deepest main-thread frames so a "not responding" hang is
    diagnosed without a debugger; the capture records every thread in case the
    block is not on the main thread. Both are rate-limited and best-effort.
    """
    where = " <- ".join(stall.stack[:8]) or "stack unavailable"
    try:
        error_log.log(f"Main-loop stall {stall.lag_ms:.0f} ms: {where}", code="ui.main_loop_stall")
    except Exception:  # noqa: BLE001 - logging must never break the monitor it reports on
        pass
    stall_diagnostics.dump(tag=f"main-loop stall {stall.lag_ms:.0f} ms")


class JankMonitor:
    """Post the main-loop heartbeat and poll it from a monitor thread."""

    def __init__(self, *, threshold_ms: float = jank_watchdog.DEFAULT_THRESHOLD_MS,
                 beat_ms: int = BEAT_MS, poll_ms: int = POLL_MS,
                 timeout_add: Callable[[int, Callable[[], bool]], int] | None = None,
                 source_remove: Callable[[int], None] | None = None,
                 watchdog: _Watchdog | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if timeout_add is None or source_remove is None:
            from gi.repository import GLib
            timeout_add = timeout_add or GLib.timeout_add
            source_remove = source_remove or GLib.source_remove
        self._timeout_add = timeout_add
        self._source_remove = source_remove
        self._beat_ms = int(beat_ms)
        self._poll_s = max(int(poll_ms), 1) / 1000.0
        self._clock = clock
        self.watchdog: _Watchdog = (watchdog if watchdog is not None
                                    else jank_watchdog.JankWatchdog(
                                        threshold_ms=threshold_ms, clock=clock,
                                        capture_stack=main_thread_stack,
                                        on_stall=log_stall))
        self.max_lag_ms = 0.0
        self._beat_source: int | None = None
        self._stopped = False
        self._thread: threading.Thread | None = None
        self._scope: task_runtime.Scope | None = None

    def start(self) -> None:
        """Begin monitoring; safe to call once."""
        if self._stopped:
            return
        jank_watchdog.install(cast(jank_watchdog.JankWatchdog, self.watchdog))
        if self._thread is None:
            runtime = task_runtime.shared()
            self._scope = runtime.scope()
            self._thread = runtime.spawn_daemon(
                "jank-monitor", self._scope, self._run, thread_name="jank-monitor",
            )
            if self._thread is None:
                self._scope.cancel()
                self._scope = None
                raise RuntimeError("jank monitor task could not start")
        if self._beat_source is None:
            self._beat_source = self._timeout_add(self._beat_ms, self._beat)

    def stop(self) -> None:
        """Stop the monitor and release the registry; never raises."""
        self._stopped = True
        if self._scope is not None:
            self._scope.cancel()
        if self._beat_source is not None:
            try:
                self._source_remove(self._beat_source)
            except Exception:  # noqa: BLE001 - best-effort source removal
                pass
            self._beat_source = None
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        if jank_watchdog.current() is self.watchdog:
            jank_watchdog.install(None)

    def smoke_stall(self) -> bool:
        """True when the isolated smoke saw a stall past its hard limit."""
        return self.max_lag_ms >= SMOKE_STALL_MS

    def _beat(self) -> bool:
        self.watchdog.beat()
        return not self._stopped

    def _run(self, scope: task_runtime.Scope) -> None:
        while not scope.wait(self._poll_s):
            stall = self.watchdog.poll()
            if stall is not None:
                self.max_lag_ms = max(self.max_lag_ms, float(stall.lag_ms))


class JankMonitorMixin:
    """Start/stop the monitor and gate the isolated smoke (#442)."""

    jank_monitor: JankMonitor | None = None

    def _start_jank_monitor(self) -> None:
        if not jank_watchdog.enabled_from(config=getattr(self, "cfg", None)):
            return
        try:
            stall_diagnostics.enable_default()
            self.jank_monitor = JankMonitor()
            self.jank_monitor.start()
        except Exception as exc:  # noqa: BLE001 - monitoring must never keep the desktop from starting
            # Monitoring must never keep the desktop from starting.
            self.jank_monitor = None
            print(f"SmoothCast jank monitor unavailable: {exc}", file=sys.stderr)

    def _check_jank_gate(self) -> None:
        """Raise when the scripted journey stalled the main loop; else stop."""
        monitor = self.jank_monitor
        if monitor is None:
            return
        if monitor.smoke_stall():
            raise RuntimeError(
                f"main-loop stall over {jank_ui_smoke_limit():.0f} ms "
                f"({monitor.max_lag_ms:.0f} ms)")
        self._stop_jank_monitor()

    def _stop_jank_monitor(self) -> None:
        monitor = self.jank_monitor
        if monitor is not None:
            monitor.stop()
            self.jank_monitor = None


def jank_ui_smoke_limit() -> float:
    return SMOKE_STALL_MS
