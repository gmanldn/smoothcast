"""Why catalogue details or artwork are absent: one small closed set of reasons (#10755).

A lookup already answers "nothing" in many places. Those places only ``note`` a
reason; whoever started the lookup on that thread reads it with ``watching``. No
title, path, address or other free text can be recorded, here or in diagnostics.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

AMBIGUOUS, LOOKUP_OFF = "ambiguous", "lookup_off"
PROVIDER_FAILED, IMAGE_FAILED = "provider_failed", "image_failed"
# The one that explains most comes first when a lookup met several.
REASONS = (IMAGE_FAILED, AMBIGUOUS, PROVIDER_FAILED, LOOKUP_OFF)
SURFACES = ("details", "artwork")


class _Watch:
    def __init__(self):
        self.seen: set[str] = set()

    @property
    def reason(self) -> str | None:
        return next((reason for reason in REASONS if reason in self.seen), None)


_watch: ContextVar[_Watch | None] = ContextVar("lookup_reason", default=None)
_lock = Lock()
_shown: dict[str, str | None] = dict.fromkeys(SURFACES)
_counts = {surface: dict.fromkeys(REASONS, 0) for surface in SURFACES}


@contextmanager
def watching():
    """Collect the reasons noted on this thread while the block runs."""
    watch = _Watch()
    token = _watch.set(watch)
    try:
        yield watch
    finally:
        _watch.reset(token)


def note(reason: str) -> None:
    watch = _watch.get()
    if watch is not None and reason in REASONS:
        watch.seen.add(reason)


def note_failed(url: str) -> None:
    """A catalogue request failed. A missing episode is also an HTTP error, so it proves nothing."""
    if "/episodebynumber?" not in url:
        note(PROVIDER_FAILED)


def publish(doc: dict, *, details: str | None, artwork: str | None) -> None:
    """Put the current reasons in the room status and count each change for diagnostics."""
    for surface, reason in (("details", details), ("artwork", artwork)):
        reason = reason if reason in REASONS else None
        if reason is not None:
            doc[surface + "_reason"] = reason
        with _lock:
            if reason is not None and reason != _shown[surface]:
                _counts[surface][reason] += 1
            _shown[surface] = reason


def summary() -> dict:
    """For diagnostics: the reason showing now, and how often each has appeared since the start."""
    with _lock:
        return {surface: {"now": _shown[surface], "appeared": dict(_counts[surface])} for surface in SURFACES}
