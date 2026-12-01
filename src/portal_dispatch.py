"""Portal dispatch with cached reads and a replaceable serialized owner scheduler."""
from __future__ import annotations

import threading
from typing import Callable, Protocol

import command_trace
from portal_errors import PortalRequestError

# Tests and headless portal readers can import the dispatcher without GTK.
# The test harness may inject a fake here; real GTK is loaded only for writes.
GLib = None


def _glib():
    global GLib
    if GLib is None:
        from gi.repository import GLib as gtk_glib
        GLib = gtk_glib
    return GLib


class OwnerScheduler(Protocol):
    """Schedule a callback on the sole state owner; never run it on HTTP workers."""

    def idle_add(self, callback: Callable[[], bool]) -> object: ...
    def source_remove(self, token: object) -> object: ...


def dispatch(w, operation: str, payload: dict, *,
             scheduler: OwnerScheduler | None = None) -> object:
    """Serve cached reads directly; send writes to the selected sole owner.

    GTK remains the legacy default. A headless service supplies its own
    serialized scheduler explicitly; the HTTP payload cannot select it.
    """
    if operation == "status":
        if w._closing:
            raise PortalRequestError(503, "SmoothCast is shutting down")
        snapshot = getattr(w, "_portal_status", None)
        state = snapshot.read() if snapshot is not None else None
        if state is None:
            raise PortalRequestError(503, "Status snapshot is not ready")
        return state
    completed = threading.Event()
    cancelled = threading.Event()
    result: list[object] = []

    def run():
        if cancelled.is_set():
            return False
        try:
            result.append(w._portal_handle(operation, payload))
        except Exception as exc:  # noqa: BLE001 - any handler failure is returned to the waiting caller
            result.append(exc)
        finally:
            completed.set()
            try:
                w._publish_portal_status()
            except Exception:  # noqa: BLE001 - status publish is best-effort
                pass
        return False

    run = command_trace.propagate(run) or run
    owner = scheduler if scheduler is not None else _glib()
    source_id = owner.idle_add(run)
    if not completed.wait(4):
        cancelled.set()
        try:
            owner.source_remove(source_id)
        except Exception:  # noqa: BLE001 - removing an already-gone source is harmless
            pass
        raise PortalRequestError(503, "SmoothCast did not respond in time")
    if result and isinstance(result[0], Exception):
        raise result[0]
    return result[0] if result else {}
