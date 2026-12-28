"""STOP a LOAD that Stop withdrew while it was in flight. GTK-free.

The receiver keeps playing the replaced stream until the new LOAD lands, and may
start the new one after Stop was pressed. STOP goes only to a receiver reporting
one of our exact URLs; any other content is another sender's and is left alone. A LOAD
not seen by then (or whose STOP was refused) is watched for a while longer, until
the next LOAD is offered to the receiver, or close.
"""
from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable
from typing import Any

import castctl
import native_youtube
import playback_state
import task_runtime

SETTLE = 6.0  # seconds a dispatched LOAD may still take to start
POLL = 0.2
LATE = 60.0  # seconds a LOAD that had not landed is still watched for
LATE_POLL = 2.0


class LateWatch:
    """Stop a withdrawn LOAD that lands after ``stop`` gave up; never blocks ``stop``.

    One lock covers check-cancelled, read and STOP, so ``cancel`` returns only once
    no STOP of this watch can still be sent.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scope: task_runtime.Scope | None = None

    def cancel(self) -> None:
        if self._scope is not None:
            self._scope.cancel()  # no further pass
        with self._lock:  # and none still in flight
            pass

    def start(self, device: str, ours: dict, guard: Callable[[], None],
              unconfirmed: Callable[[], None] = lambda: None) -> None:
        self.cancel()
        runtime = task_runtime.shared()
        self._scope = runtime.scope(LATE)  # ends it: cancel, shutdown or the deadline
        runtime.spawn_daemon("late-landing", self._scope,
                             lambda scope: self._run(device, ours, guard, unconfirmed, scope),
                             thread_name="sc-late-landing")

    def follow(self, step: Callable[[], bool]) -> None:
        """Run ``step`` until it says it has finished; same lock, ``cancel`` and bound."""
        self.cancel()
        runtime = task_runtime.shared()
        self._scope = runtime.scope(LATE)
        runtime.spawn_daemon("late-landing", self._scope,
                             lambda scope: self._follow(step, scope),
                             thread_name="sc-late-landing")

    def _follow(self, step, scope: task_runtime.Scope) -> None:
        while not scope.wait(LATE_POLL):
            with self._lock:
                if scope.cancelled or step():
                    return

    def _run(self, device, ours: dict, guard, unconfirmed, scope: task_runtime.Scope) -> None:
        refused = False  # our film was last seen playing and its STOP was not accepted
        while not scope.wait(LATE_POLL):
            with self._lock:
                if scope.cancelled:
                    break
                content = _playing(device, 2.0)
                if content in ours:
                    try:
                        guard()
                    except Exception:  # noqa: BLE001 - unknown target identity never authorises transport
                        refused = True
                        break
                    refused = not ours[content].stop_owned_hls(device, content)
                elif content is not None:  # an unreadable TV proves nothing
                    refused = False
        # Outside the lock: the owner may hold its own while it waits in ``cancel``.
        if refused and not scope.revoked:
            unconfirmed()


def _playing(device: str, timeout: float) -> str | None:
    """The content the receiver reports as playing, "" for none, None when unreadable."""
    try:
        info = castctl.info(device, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - an unreadable TV is asked again until the deadline
        castctl.log_backend_failure(f"Withdrawn Cast status failed: {exc}")
        return None
    if not info:
        return None
    playing = castctl.player_state(info) in playback_state.PLAYING_STATES
    return str(info.get("content_id") or "") if playing else ""


def close_youtube(late: LateWatch, read: Callable[[], dict | None], quit_app: Callable[[], None],
                  video: str, before: dict | None, seen) -> bool:
    """Close the YouTube app once it shows the ``video`` we sent: now (True), or from
    ``late``. Never for another sender's video."""
    def look() -> bool | None:
        try:
            verdict = native_youtube.ours_to_close(read() or {}, video, before, seen)
            if verdict:
                quit_app()
            return verdict
        except Exception as exc:  # noqa: BLE001 - asked again until the deadline
            castctl.log_backend_failure(f"YouTube stop while loading failed: {exc}")
            return None

    closed = look()
    if closed is None:
        late.follow(lambda: look() is not None)
    return closed is True


def track(session: Any, offered: list) -> None:
    """Remember the URL ``session`` is about to offer the receiver."""
    forward = getattr(session, "on_receiver_load", None)
    session.on_receiver_load = functools.partial(_offer, session, forward, offered)


def _offer(session, forward, offered: list, url: str) -> bool:
    if forward is not None and not forward(url):
        return False
    offered.append((session, url))
    return True


def stop(device: str, retired: tuple[Any, str] | None, offered: list,
         cutoff: Callable[[], float | None] = lambda: None,
         late: LateWatch | None = None, guard: Callable[[], None] = lambda: None,
         unconfirmed: Callable[[], None] = lambda: None) -> bool:
    """True once a STOP for one of our URLs was accepted and nothing of ours came after.

    ``cutoff`` is asked on every pass: a monotonic time to give up by (a newer LOAD
    waiting, or the exit budget), or None. One status read is always made.
    """
    ours = {url: session for session, url in ([retired] if retired else []) + offered}
    if not ours:
        return False
    newest = offered[-1][1] if offered else None
    sent: set[str] = set()
    accepted = False
    deadline = time.monotonic() + SETTLE
    while True:
        cap = cutoff()
        limit = deadline if cap is None else min(deadline, cap)
        content = _playing(device, max(1.0, min(2.0, limit - time.monotonic())))
        if content:
            if content not in ours:
                break
            if content not in sent:
                accepted = ours[content].stop_owned_hls(device, content)  # the latest verdict counts
                if accepted:  # a refused one is asked again
                    sent.add(content)
        refused = bool(content) and content not in sent
        if time.monotonic() >= limit or (not refused and (newest is None or newest in sent)):
            break
        time.sleep(POLL)
    unseen = {url: session for session, url in offered if url not in sent}
    if late is not None and newest in unseen:
        late.start(device, unseen, guard, unconfirmed)
    return accepted
