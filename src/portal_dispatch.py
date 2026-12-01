"""Portal operation dispatch: serve cached reads, marshal GTK work to GTK (#700)."""
from __future__ import annotations

import threading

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


def dispatch(w, operation: str, payload: dict) -> object:
    """Serve cached reads directly and marshal all GTK-owned work to GTK."""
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
    glib = _glib()
    source_id = glib.idle_add(run)
    if not completed.wait(4):
        cancelled.set()
        try:
            glib.source_remove(source_id)
        except Exception:  # noqa: BLE001 - removing an already-gone source is harmless
            pass
        raise PortalRequestError(503, "SmoothCast did not respond in time")
    if result and isinstance(result[0], Exception):
        raise result[0]
    return result[0] if result else {}
