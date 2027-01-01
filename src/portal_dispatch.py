"""Portal dispatch with cached reads and a replaceable serialized owner scheduler."""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future
import threading
from typing import Callable, Protocol

import error_log
import command_trace
import owner_loop
from portal_errors import PortalRequestError

OWNER_WAIT_SECONDS = 4  # how long one request waits for the owner loop before answering busy

# Tests may inject a fake GLib here. Otherwise the owner's installed loop
# (GLib on the desktop, OwnerLoop headless) schedules writes: no GTK import.
GLib = None


def _glib():
    return GLib if GLib is not None else owner_loop


class OwnerScheduler(Protocol):
    """Schedule a callback on the sole state owner; never run it on HTTP workers."""

    def idle_add(self, callback: Callable[[], bool]) -> object: ...
    def source_remove(self, token: object) -> object: ...



class BoundedOwnerScheduler:
    """One dedicated daemon state owner, with bounded FIFO admission.

    Only short state transitions belong here: media, disk and network work
    must be submitted to their own workers. A timed-out running callback
    cannot be revoked; callers must use the existing mutation receipts.
    """

    def __init__(self, capacity: int = 32) -> None:
        if type(capacity) is not int or not 1 <= capacity <= 256:
            raise ValueError("owner capacity must be between 1 and 256")
        self._capacity = capacity
        self._condition = threading.Condition()
        self._pending: deque[tuple[Future, Callable[[], bool]]] = deque()
        self._closed = False
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="sc-room-owner")
        self._thread.start()

    def idle_add(self, callback: Callable[[], bool]) -> Future:
        with self._condition:
            if self._closed:
                raise PortalRequestError(503, "SmoothCast is shutting down")
            if threading.current_thread() is self._thread:
                raise PortalRequestError(503, "Nested control dispatch is not supported")
            if len(self._pending) >= self._capacity:
                raise PortalRequestError(503, "Control queue is busy; retry shortly")
            token: Future = Future()
            self._pending.append((token, callback))
            self._condition.notify()
            return token

    def source_remove(self, token: object) -> bool:
        # Remove cancelled entries immediately rather than retaining closures
        # until the blocked owner eventually becomes available.
        with self._condition:
            for entry in self._pending:
                if entry[0] is token:
                    self._pending.remove(entry)
                    break
            else:
                return False
        return entry[0].cancel()

    def _loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or bool(self._pending))
                if self._closed:
                    return
                token, callback = self._pending.popleft()
                if not token.set_running_or_notify_cancel():
                    del token, callback
                    continue
            try:
                try:
                    result = callback()
                except BaseException as exc:  # noqa: BLE001 - report failed callback and keep owner alive
                    token.set_exception(exc)
                else:
                    try:
                        token.set_result(result)
                    finally:
                        del result
            finally:
                # This thread can remain idle indefinitely. Do not root the
                # last request, result or exception traceback in its frame.
                del token, callback

    def shutdown(self, budget: float = 0.25) -> bool:
        """Reject new work, cancel pending callbacks and report a blocked owner."""
        with self._condition:
            self._closed = True
            pending = list(self._pending)
            self._pending.clear()
            self._condition.notify_all()
        for token, _callback in pending:
            token.cancel()
        if threading.current_thread() is self._thread:
            return False
        self._thread.join(max(0.0, budget))
        return not self._thread.is_alive()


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
            if operation == "host_folders":
                import portal_host_folders
                result.append(portal_host_folders.apply(w, payload))
            elif operation == "host_playback":
                import portal_host_playback
                result.append(portal_host_playback.apply(w, payload))
            else:
                result.append(w._portal_handle(operation, payload))
        except Exception as exc:  # noqa: BLE001 - any handler failure is returned to the waiting caller
            result.append(exc)
        finally:
            # Queue edits are synchronous: a successful receipt must not race
            # the cached status read that immediately follows it. Other commands
            # keep their existing prompt acknowledgement semantics.
            queue_edit = operation in {"queue_remove", "queue_move", "queue_next", "queue_clear",
                                       "queue_add_key", "queue_youtube", "queue_server_film"}
            if not queue_edit:
                completed.set()
            # Republishing the status is a best-effort convenience for HTTP
            # readers. A host that does not offer the hook is simply skipped
            # instead of being reported as a failed cleanup; a hook that is
            # present but raises is still logged as a cleanup failure.
            publish = getattr(w, "_publish_portal_status", None)
            if publish is not None:
                try:
                    publish()
                except Exception:  # noqa: BLE001 - status publish is best-effort
                    error_log.log_throttled("Portal status publish after a command failed", "Portal status publish after a command failed", code="portal.dispatch_cleanup_failed")
            if queue_edit:
                completed.set()
        return False

    run = command_trace.propagate(run) or run
    owner = scheduler if scheduler is not None else _glib()
    source_id = owner.idle_add(run)
    if isinstance(source_id, Future):
        # Cancellation before execution is terminal. A shutting-down owner
        # must not leave its HTTP waiter asleep until the ordinary deadline.
        def wake_cancelled(token: Future) -> None:
            if token.cancelled():
                completed.set()

        source_id.add_done_callback(wake_cancelled)
    if not completed.wait(OWNER_WAIT_SECONDS):
        cancelled.set()
        try:
            owner.source_remove(source_id)
        except Exception:  # noqa: BLE001 - removing an already-gone source is harmless
            error_log.log_throttled("Removing a timed-out portal command source failed", "Removing a timed-out portal command source failed", code="portal.dispatch_cleanup_failed")
        raise PortalRequestError(503, "SmoothCast did not respond in time")
    if isinstance(source_id, Future) and source_id.cancelled():
        raise PortalRequestError(503, "SmoothCast cancelled the queued command")
    if result and isinstance(result[0], Exception):
        raise result[0]
    return result[0] if result else {}
