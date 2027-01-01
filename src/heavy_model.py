"""One long model job at a time in this SmoothCast, whoever starts it.

Preparing a song and transcribing a queued film each keep two cores and gigabytes of memory busy
for minutes. Both take their turn here before they start a child and give it back when it ends.
"""
from __future__ import annotations

import threading

_lock = threading.Lock()
_holder = ""


def take(who: str) -> bool:
    """True when it is ``who``'s turn now; never waits."""
    global _holder
    with _lock:
        if _holder in ("", who):
            _holder = who
            return True
        return False


def release(who: str) -> None:
    global _holder
    with _lock:
        if _holder == who:
            _holder = ""


def holder() -> str:
    """Who is at work now, or ""."""
    with _lock:
        return _holder
