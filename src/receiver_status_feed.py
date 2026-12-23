"""Push/poll receiver status transport, independent of outcome classification."""
from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, Protocol

import castctl
import task_runtime



class ReceiverWatch(Protocol):
    """What the feed needs from a watch; structural, so this module never imports receiver_watch."""

    item: Any

    def feed(self, info: Any) -> Any: ...

POLL_INTERVAL = 1.0     # status poll while armed, only when the backend has no push
CONFIRM_INTERVAL = 0.5  # reads that confirm a pushed loss (about 1.5 s to report)


class StatusFeed:
    """Deliver one device's status to a ``ReceiverWatch`` until ``close``.

    The loop is a ``task_runtime`` daemon (ARCH-08: no raw threads); ``close`` cancels
    its scope, which also wakes any wait at once."""

    def __init__(self, watch: ReceiverWatch, *, interval: float = POLL_INTERVAL,
                 confirm_interval: float = CONFIRM_INTERVAL,
                 info: Callable[[str], dict | None] | None = None,
                 runtime: task_runtime.Runtime | None = None) -> None:
        self._watch = watch
        self._interval = interval
        self._confirm_interval = confirm_interval
        self._info = info or (lambda device: castctl.info(device, timeout=2))
        self._runtime = runtime or task_runtime.shared()
        self._suspect = threading.Event()
        self._scope: task_runtime.Scope | None = None
        self._thread: threading.Thread | None = None
        self._push: castctl.CastStatusWatch | None = None

    def start(self, device: str) -> None:
        if self._scope is not None:
            return
        if castctl.supports_push_status():
            push = castctl.CastStatusWatch(self._pushed)
            if push.select(device, True):
                self._push = push
        self._scope = self._runtime.scope()
        self._thread = self._runtime.spawn_daemon(
            "receiver-watch", self._scope, lambda scope: self._run(scope, device),
            thread_name="sc-receiver-watch")

    def _pushed(self, info: dict | None) -> None:
        self._watch.feed(info)
        if castctl.player_state(info) == "OFFLINE":
            self._suspect.set()  # push goes quiet once the link is gone: confirm by reads

    def _read(self, device: str) -> dict | None:
        try:
            return self._info(device)
        except Exception:  # noqa: BLE001 - a failed read is an unavailable read
            return None

    def _run(self, scope: task_runtime.Scope, device: str) -> None:
        while not scope.cancelled:
            if self._push is None:
                if not scope.wait(self._interval) and self._watch.item is not None:
                    self._watch.feed(self._read(device))
                continue
            if not self._suspect.wait(0.5):
                continue
            self._suspect.clear()
            while not scope.wait(self._confirm_interval) and self._watch.item is not None:
                info = self._read(device)
                self._watch.feed(info)
                if castctl.player_state(info) != "OFFLINE":
                    break  # alive again (or settled): back to push

    def alive(self) -> bool:
        """The poll loop is running (a started feed whose loop died reports False)."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def close(self) -> None:
        scope, self._scope = self._scope, None
        if scope is not None:
            scope.cancel()
        self._suspect.set()
        push, self._push = self._push, None
        if push is not None:
            push.close()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)
