"""How many media checks may run at once, and what a caller hears when all slots are busy (#10331)."""
from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from typing import Any, Callable, Iterator, TypeVar

from async_jobs import UserFacingError
import errors


class StreamError(RuntimeError):
    pass


class StreamPreparationError(StreamError, UserFacingError):
    """An expected playback preparation failure with copy safe to display."""


class ProbeBusy(StreamPreparationError):
    """No probe slot came free in time. Nothing is known about the file: never discard it for this."""


def refusal_words(exc: BaseException) -> str:
    """What to tell the room when the probe refused a file, or "" for any other failure."""
    code = str(getattr(exc, "code", ""))
    return errors.CATALOGUE[code].message if code.startswith("media.probe_") and code in errors.CATALOGUE else ""


BUSY = "SmoothCast is busy checking other files. Try again in a moment."
SLOT_WAIT_SECONDS = 10.0  # apart from the probe's own timeout, and well inside a cast's 35 s
# Uploads, queue checks, downloads and artwork share two slots. Starting playback has its own.
_BACKGROUND_SLOTS = threading.BoundedSemaphore(2)
_PLAYBACK_SLOT = threading.BoundedSemaphore(1)
_holds_slot: contextvars.ContextVar[bool] = contextvars.ContextVar("probe_slot_held", default=False)
_T = TypeVar("_T")


@contextlib.contextmanager
def _slot(slots: threading.Semaphore, wait: float, cancel: threading.Event | None) -> Iterator[None]:
    """Hold one slot for the block; a probe inside it takes no second one."""
    if _holds_slot.get():
        yield
        return
    if not slots.acquire(blocking=False):  # a free slot costs nothing, not even a clock read
        limit = time.monotonic() + wait
        while not slots.acquire(timeout=0.05):
            if cancel is not None and cancel.is_set():
                raise StreamError("Next-item prewarm cancelled")
            if time.monotonic() >= limit:
                raise ProbeBusy(BUSY, code="media.probe_busy")
    try:
        token = _holds_slot.set(True)
        try:
            yield
        finally:
            _holds_slot.reset(token)
    finally:
        slots.release()


def in_background(call: Callable[..., _T], *args: Any, wait: float = SLOT_WAIT_SECONDS,
                  stop: threading.Event | None = None, **kwargs: Any) -> _T:
    """Run *call*, which probes on this thread, in a background slot instead of the playback one.

    The slot is taken before *call* starts: a Play of the same file shares a running probe,
    but never waits for one that is itself still waiting. *stop* ends the wait.
    """
    with _slot(_BACKGROUND_SLOTS, wait, stop):
        return call(*args, **kwargs)
