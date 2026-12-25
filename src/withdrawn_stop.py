"""STOP a LOAD that Stop withdrew while it was in flight. GTK-free.

The receiver keeps playing the replaced stream until the new LOAD lands, and may
start the new one after Stop was pressed. STOP goes only to a receiver reporting
one of our exact URLs; any other content is another sender's and is left alone.
"""
from __future__ import annotations

import functools
import time
from typing import Any

import castctl
import playback_state

SETTLE = 6.0  # seconds a dispatched LOAD may still take to start
POLL = 0.2


def track(session: Any, offered: list) -> None:
    """Remember the URL ``session`` is about to offer the receiver."""
    forward = getattr(session, "on_receiver_load", None)
    session.on_receiver_load = functools.partial(_offer, session, forward, offered)


def _offer(session, forward, offered: list, url: str) -> bool:
    if forward is not None and not forward(url):
        return False
    offered.append((session, url))
    return True


def stop(device: str, retired: tuple[Any, str] | None, offered: list) -> bool:
    """True once a STOP for one of our URLs was accepted and nothing of ours came after."""
    ours = {url: session for session, url in ([retired] if retired else []) + offered}
    if not ours:
        return False
    newest = offered[-1][1] if offered else None
    sent: set[str] = set()
    accepted = False
    deadline = time.monotonic() + SETTLE
    while True:
        try:
            info = castctl.info(device, timeout=2.0)
        except Exception as exc:  # noqa: BLE001 - an unreadable TV is asked again until the deadline
            castctl.log_backend_failure(f"Withdrawn Cast status failed: {exc}")
            info = None
        content = str((info or {}).get("content_id") or "")
        if content and castctl.player_state(info) in playback_state.PLAYING_STATES:
            if content not in ours:
                return accepted
            if content not in sent:
                sent.add(content)
                accepted = ours[content].stop_owned_hls(device, content)  # the latest verdict counts
        if newest is None or newest in sent or time.monotonic() >= deadline:
            return accepted
        time.sleep(POLL)
