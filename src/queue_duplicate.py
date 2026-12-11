"""Truthful reply for re-adding a title that is already queued or playing (#4459).

GTK-free and socket-free: the queue controller builds the notice and the HTTP
slice only forwards its ``duplicate`` hint.
"""
from __future__ import annotations

ALREADY_QUEUED = "Already in Up Next."
ALREADY_PLAYING = "Already playing."


class QueueNotice(str):
    """A successful queue reply that also names the row a re-add matched (#4459).

    Still a plain message for every existing caller; ``duplicate`` is
    ``{"id": <queue row id or None>, "playing": bool}`` and travels with the
    command receipt, so an identical retry replays the same hint.
    """

    duplicate: dict

    def __new__(cls, message: str, duplicate: dict) -> "QueueNotice":
        notice = super().__new__(cls, message)
        notice.duplicate = duplicate
        return notice


def duplicate_notice(queue: list[str], current: str | None, path: str,
                     queue_id: str) -> QueueNotice | None:
    """Notice for adding ``path`` when it is already queued or playing, else None.

    Identity is the resolved file behind the caller's content key, compared
    with the authoritative queue; display names play no part.
    """
    queued = path in queue
    if current is not None and path == current:
        return QueueNotice(ALREADY_PLAYING, {"id": queue_id if queued else None, "playing": True})
    if queued:
        return QueueNotice(ALREADY_QUEUED, {"id": queue_id, "playing": False})
    return None
