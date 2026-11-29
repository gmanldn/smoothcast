"""HTTP-facing queue mutation slice, isolated from sockets (#689)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class PortalHost(Protocol):
    """Small queue surface required by the queue request handler."""

    queue_ids: set[str]

    def execute_queue_command(self, participant_id: str, body: dict,
                              *, session_key: str | None = None) -> tuple[int, str]: ...


@dataclass(frozen=True)
class QueueReply:
    status: int
    message: str
    queue_command_id: object = None
    conflict: bool = False
    error_code: str | None = None


def dispatch_queue_edit(host: PortalHost, participant_id: str, action: str,
                        body: dict, *, session_key: str | None = None) -> QueueReply | None:
    """Validate and execute queue edits; return ``None`` for other actions."""
    if action not in {"queue_remove", "queue_move", "queue_next", "queue_clear"}:
        return None
    if action in {"queue_remove", "queue_move", "queue_next"}:
        item_id = body.get("id")
        if not isinstance(item_id, str) or item_id not in host.queue_ids:
            return QueueReply(404, "That queue item is no longer here",
                              error_code="room.queue_item_gone")
    if action == "queue_move":
        position = body.get("position")
        if isinstance(position, bool) or not isinstance(position, int) or position < 0:
            return QueueReply(400, "Queue position must be a non-negative integer")
    status, message = host.execute_queue_command(
        participant_id, body, session_key=session_key)
    return QueueReply(status, message, body.get("queue_command_id"), conflict=status == 409)
