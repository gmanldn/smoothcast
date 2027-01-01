"""Push/poll receiver status transport, independent of outcome classification."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import castctl
import task_runtime



class ReceiverWatch(Protocol):
    """What the feed needs from a watch; structural, so this module never imports receiver_watch."""

    item: Any
    playing_ours: bool

    def bind_feed(self, token: object) -> None: ...

    def retire_feed(self, token: object) -> None: ...

    def feed(self, info: Any, *, feed_token: object | None = None) -> Any: ...

POLL_INTERVAL = 1.0     # status poll while armed, only when the backend has no push
ASK_INTERVAL = 5.0      # with push: how often a TV playing our stream is asked where it is (#10650)
CONFIRM_INTERVAL = 0.5  # reads that confirm a pushed loss (about 1.5 s to report)


class StatusFeed:
    """Deliver one device's status to a ``ReceiverWatch`` until ``close``.

    The loop is a ``task_runtime`` daemon (ARCH-08: no raw threads); ``close`` cancels
    its scope, which also wakes any wait at once."""

    def __init__(self, watch: ReceiverWatch, *, interval: float = POLL_INTERVAL,
                 confirm_interval: float = CONFIRM_INTERVAL,
                 ask_interval: float = ASK_INTERVAL,
                 info: Callable[[str], dict | None] | None = None,
                 runtime: task_runtime.Runtime | None = None) -> None:
        self._watch = watch
        self._interval = interval
        self._confirm_interval = confirm_interval
        self._ask_interval = ask_interval
        self._info = info or (lambda device: castctl.info(device, timeout=2))
        self._runtime = runtime or task_runtime.shared()
        self._suspect = threading.Event()
        self._token: object | None = None
        self._scope: task_runtime.Scope | None = None
        self._thread: threading.Thread | None = None
        self._push: castctl.CastStatusWatch | None = None

    def start(self, device: str) -> None:
        if self._scope is not None:
            return
        token = self._token = object()
        self._suspect.clear()
        self._watch.bind_feed(token)
        if castctl.supports_push_status():
            push = castctl.CastStatusWatch(lambda info: self._pushed(info, token))
            if push.select(device, True):
                self._push = push
        self._scope = self._runtime.scope()
        self._thread = self._runtime.spawn_daemon(
            "receiver-watch", self._scope, lambda scope: self._run(scope, device, token),
            thread_name="sc-receiver-watch")

    def _pushed(self, info: dict | None, token: object) -> None:
        if token is not self._token:
            return
        if castctl.player_state(info) == "OFFLINE":
            # Multiple transport-state notifications can describe one blip.
            # Only the bounded confirmation reads count toward loss.
            self._suspect.set()
            return
        self._watch.feed(info, feed_token=token)

    def _read(self, device: str) -> dict | None:
        try:
            return self._info(device)
        except Exception:  # noqa: BLE001 - a failed read is an unavailable read
            return None

    def _ask(self, device: str) -> None:
        """A TV pushes only what it calls a change; a picture that stands still while it
        says PLAYING is none. Its answer arrives as an ordinary push."""
        try:
            castctl.request_status(device)
        except Exception:  # noqa: BLE001 - one unsent question; the connection reports its own loss
            return

    def _run(self, scope: task_runtime.Scope, device: str, token: object) -> None:
        asked = time.monotonic()
        while not scope.cancelled:
            if self._push is None:
                if not scope.wait(self._interval) and self._watch.item is not None:
                    self._watch.feed(self._read(device), feed_token=token)
                continue
            if not self._suspect.wait(min(0.5, self._ask_interval)):
                if time.monotonic() - asked >= self._ask_interval and self._watch.playing_ours:
                    asked = time.monotonic()
                    self._ask(device)
                if self._watch.short_end_held and not scope.wait(self._confirm_interval):
                    self._watch.feed(self._read(device), feed_token=token)
                continue
            self._suspect.clear()
            while not scope.wait(self._confirm_interval) and self._watch.item is not None:
                info = self._read(device)
                self._watch.feed(info, feed_token=token)
                if castctl.player_state(info) != "OFFLINE":
                    break  # alive again (or settled): back to push

    def alive(self) -> bool:
        """The poll loop is running (a started feed whose loop died reports False)."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def close(self) -> None:
        token, self._token = self._token, None
        if token is not None:
            self._watch.retire_feed(token)  # before cancellation or a blocking close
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
