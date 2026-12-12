"""Always-on house coordinator ("sc-core").

Started on every launch — including a bare ZIP download run with no install —
this keeps the mesh alive on a private LAN so other nodes and web clients join
the house automatically (VISION: trusted home LAN, "discovery is membership").
One daemon thread samples a bounded, read-only snapshot of what the house is
doing: mesh state, nodes, receivers, web clients and what is being cast.

It is deliberately tiny and defensive. It owns no sockets, casts or receivers,
never imports GTK, never raises and self-heals a stopped mesh instead of acting
on playback (design principle: observation never acts). It only ever calls the
existing ``cast_mesh`` hook, which itself is failure-proof.
"""
from __future__ import annotations

from collections.abc import Callable
import secrets
from copy import deepcopy
from dataclasses import dataclass
import threading
import time
from typing import Any

import lan_interfaces
import task_runtime

INTERVAL_S = 3.0
JOIN_TIMEOUT_S = 2.0
MAX_ACTIVITIES = 4
_MAX_TEXT = 64


@dataclass(frozen=True)
class CorePorts:
    """Process-neutral coordinator boundary; callbacks own their transport.

    The legacy window adapter remains the only production mesh owner until
    the supervised process migration is qualified.
    """

    closing: Callable[[], bool]
    ensure_mesh: Callable[[str], None]
    mesh_summary: Callable[[], dict[str, Any]]
    cast_summary: Callable[[], dict[str, Any]]


class ScCore:
    """Coordinate the mesh from one small, robust daemon thread.

    *resolve* returns a private LAN address or None (no sockets are opened while
    it is None). *mesh_start* is the existing ``cast_mesh.start`` hook, injectable
    for tests. Reads only detached values, so it can never block or disturb GTK.
    """

    def __init__(self, window: object | None = None, *, ports: CorePorts | None = None,
                 interval_s: float = INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 resolve: Callable[[], str | None] | None = None,
                 mesh_start: Callable[[object, str], None] | None = None) -> None:
        if (window is None) == (ports is None):
            raise ValueError("provide exactly one window or coordinator ports")
        self._window = window
        self._ports = ports if ports is not None else CorePorts(
            closing=lambda: bool(getattr(window, "_closing", False)),
            ensure_mesh=self._ensure_mesh,
            mesh_summary=lambda: _mesh_summary(getattr(window, "_mesh", None)),
            cast_summary=lambda: _cast_summary(window),
        )
        self._interval = max(0.5, float(interval_s))
        self._clock = clock
        self._wall = wall
        self._resolve = resolve or lan_interfaces.select_private_lan_ip
        self._mesh_start = mesh_start
        self._lock = threading.Lock()
        self._scope: task_runtime.Scope | None = None
        self._thread: threading.Thread | None = None
        self.epoch = secrets.token_hex(4)
        self.seq = 0
        self.errors = 0
        self.last_error = ""
        self._started_mono = 0.0
        self._snapshot: dict[str, Any] = _starting_snapshot(self.epoch)

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> "ScCore":
        if self._thread is not None and self._thread.is_alive():
            # A retained generation keeps its beat: after a timed-out stop the
            # core is still executing, so it must still look alive (#1993).
            self._start_core_beat()
            return self
        try:
            self._started_mono = self._clock()
        except Exception as exc:  # noqa: BLE001 - a bad clock must not stop startup
            self._record_error(exc)
        try:
            self.tick()                   # first snapshot is available immediately
        except Exception as exc:          # a bad first tick must not stop startup  # noqa: BLE001 - a bad first tick must not stop startup; recorded
            self._record_error(exc)
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        self._thread = runtime.spawn_daemon("sc-core", self._scope, self._loop,
                                            thread_name="smoothcast-sc-core")
        self._start_core_beat()
        return self

    def _start_core_beat(self) -> None:
        """Attach the GTK-free liveness beat (#1993); never raises.

        The beat has its own thread and clock, so neither this coordinator's
        mesh loop nor a wedged GTK loop can age it. sc-core owns the core
        lifecycle, so it starts the beat here.
        """
        try:
            import core_liveness

            core_liveness.start()
        except Exception:  # noqa: BLE001 - the heartbeat must never keep the core from starting
            pass

    def stop(self) -> None:
        started = self._scope is not None or self._thread is not None
        if self._scope is not None:
            self._scope.cancel()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(JOIN_TIMEOUT_S)
            except (RuntimeError, ValueError):
                pass
        # Keep the retiring generation attached while it can still execute.
        # A timed-out join must not be mistaken for a completed stop.
        if thread is not None and not thread.is_alive():
            self._thread = None
        # Retire the core beat (#1993) only once the generation is really gone:
        # a retained coordinator is still executing, so it is still alive, and
        # a supervisor must never see a beat from a dead generation.
        if started and self._thread is None:
            try:
                import core_liveness

                core_liveness.stop()
            except Exception:  # noqa: BLE001 - a failed heartbeat stop must not block shutdown
                pass

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    # -- read -----------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Detached house snapshot with a monotonic age since the last tick."""
        with self._lock:
            beat = deepcopy(self._snapshot)
        at = beat.pop("_at", None)
        beat["age_ms"] = (max(0, int((self._clock() - at) * 1000))
                          if isinstance(at, (int, float)) else 0)
        return beat

    # -- internals ------------------------------------------------------------
    def tick(self) -> None:
        """Resolve the LAN, keep the mesh alive and publish one snapshot. Never raises."""
        now = self._clock()
        address: str | None = None
        try:
            resolved = self._resolve()
            address = resolved if isinstance(resolved, str) and resolved else None
        except Exception as exc:  # noqa: BLE001 - resolve failure is recorded and the tick continues
            self._record_error(exc)
        if address is not None:
            try:
                if not self._ports.closing():
                    self._ports.ensure_mesh(address)
            except Exception as exc:  # noqa: BLE001 - mesh start failure is recorded
                self._record_error(exc)
        beat = self._sample(address, now)
        with self._lock:
            self._snapshot = beat

    def _ensure_mesh(self, address: str) -> None:
        """Start (or restart) the mesh only when it is not already running."""
        service = getattr(self._window, "_mesh", None)
        if service is not None:
            # Existing service owns all its generations. Reuse that owner so
            # a stalled loop cannot lead to concurrent sockets/cache writers.
            if callable(getattr(service, "request_recovery", None)):
                import cast_mesh
                cast_mesh.recover(self._window, service)
                return
            if getattr(service, "state", "") in {"running", "starting", "stopping", "disabled"}:
                return
        start = self._mesh_start
        if start is None:
            import cast_mesh
            start = cast_mesh.start
        start(self._window, address)

    def _sample(self, address: str | None, now: float) -> dict[str, Any]:
        self.seq += 1
        return {
            "_at": now,
            "epoch": self.epoch,
            "seq": self.seq,
            "at": self._wall(),
            "uptime_s": max(0, int(now - self._started_mono)),
            "errors": self.errors,
            "address": address,
            "mesh": deepcopy(self._ports.mesh_summary()),
            "cast": deepcopy(self._ports.cast_summary()),
        }

    def _loop(self, scope: task_runtime.Scope) -> None:
        while not scope.cancelled:
            if scope.wait(self._interval):
                return
            try:
                self.tick()
            except Exception as exc:      # a bad tick must never end the thread  # noqa: BLE001 - a bad tick must never end the thread; recorded
                self._record_error(exc)

    def _record_error(self, exc: BaseException) -> None:
        self.errors += 1
        self.last_error = f"{type(exc).__name__}: {exc}"[:200]


# Serialize attachment changes, not snapshot reads or heartbeat work.
_ATTACHMENT_LOCK = threading.Lock()


def start(window: object) -> ScCore:
    """Attach one coordinator; repeated starts retain the current live owner."""
    with _ATTACHMENT_LOCK:
        current = getattr(window, "_sc_core", None)
        if current is not None and current.running:
            return current
        core = ScCore(window)
        window._sc_core = core              # type: ignore[attr-defined]
        return core.start()


def stop(window: object) -> None:
    """Stop the coordinator for *window*; retain it on uncertain retirement."""
    with _ATTACHMENT_LOCK:
        core = getattr(window, "_sc_core", None)
        if core is not None:
            try:
                core.stop()
            except Exception:  # noqa: BLE001 - retain owner on uncertain stop
                return
            if core.running:
                return
        window._sc_core = None              # type: ignore[attr-defined]


def snapshot(window: object) -> dict[str, Any] | None:
    """Latest house snapshot for *window*, or None when the core is not running."""
    core = getattr(window, "_sc_core", None)
    if core is None:
        return None
    try:
        return core.snapshot()
    except Exception:  # noqa: BLE001 - snapshot is optional
        return None


def _starting_snapshot(epoch: str) -> dict[str, Any]:
    return {"_at": None, "epoch": epoch, "seq": 0, "at": 0.0, "uptime_s": 0,
            "errors": 0, "address": None, "mesh": _mesh_summary(None),
            "cast": {"active": False, "state": "", "mode": "", "target": ""}}


def _mesh_summary(service: object) -> dict[str, Any]:
    """Bounded view of the mesh: nodes, receivers and attached web clients."""
    if service is None:
        return {"state": "off", "nodes": 0, "receivers": 0,
                "receivers_ready": 0, "clients": 0, "activities": []}
    try:
        state = str((service.status() or {}).get("state") or "unknown")
    except Exception:  # noqa: BLE001 - status is optional; defaults to unknown
        state = "unknown"
    beat: Any = None
    try:
        beat = service.heartbeat_snapshot()
    except Exception:  # noqa: BLE001 - heartbeat is optional
        beat = None
    beat = beat if isinstance(beat, dict) else {}
    return {
        "state": state[:24],
        "nodes": _count(beat.get("nodes")),
        "receivers": _count(beat.get("targets")),
        "receivers_ready": _count(beat.get("targets_ready")),
        "clients": _count(beat.get("clients")),
        "activities": _activities(beat.get("activities")),
    }


def _cast_summary(window: object) -> dict[str, Any]:
    """What the house is casting, read from the GTK-published status (thread-safe)."""
    snapshot = getattr(window, "_core_status", None)
    read = getattr(snapshot, "read", None)
    state: Any = None
    try:
        state = read() if callable(read) else None
    except Exception:  # noqa: BLE001 - state read is optional
        state = None
    state = state if isinstance(state, dict) else {}
    return {
        "active": bool(state.get("active")),
        "state": str(state.get("state") or "")[:_MAX_TEXT],
        "mode": str(state.get("mode") or "")[:_MAX_TEXT],
        "target": str(state.get("target") or "")[:_MAX_TEXT],
    }


def _count(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(number, 1_000_000))


def _activities(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [item[:80] for item in value if isinstance(item, str) and item][:MAX_ACTIVITIES]


__all__ = ["CorePorts", "ScCore", "start", "stop", "snapshot"]
