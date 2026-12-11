"""Verdict for a STOP the receiver rejected because nothing was playing (#5553).

GTK-free and side-effect free; takes plain values so the decision is testable
without a receiver connection."""
from __future__ import annotations

from collections.abc import Callable


def stop_rejection_is_success(exc: BaseException, status: object) -> bool:
    """A rejected STOP is success when the receiver has no media session to stop.

    PyChromecast reports STOP with no active session as a failed request; the
    receiver is already in the requested state. Any other failure, or a
    rejection while a session is active, stays a failure.
    """
    try:
        from pychromecast.error import RequestFailed
    except ImportError:
        return False
    return isinstance(exc, RequestFailed) and getattr(status, "media_session_id", None) is None


def stop_media(call: Callable[[], object], read_status: Callable[[], object]) -> None:
    """Run a STOP; treat a rejection with no active media session as success."""
    try:
        call()
    except Exception as exc:  # noqa: BLE001 - narrowed by the verdict, otherwise re-raised
        if not stop_rejection_is_success(exc, read_status()):
            raise
