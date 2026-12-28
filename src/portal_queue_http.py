"""HTTP-facing queue mutation slice, isolated from sockets (#689)."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Protocol

QUEUE_EDITS = frozenset({"queue_remove", "queue_move", "queue_next", "queue_clear",
                         "queue_add_key", "play_key"})
_SEARCH_KEY = re.compile(r"qh:[0-9a-f]{32}\Z")


class PortalHost(Protocol):
    """Small queue surface required by the queue request handler."""

    def execute_queue_command(self, participant_id: str, body: dict,
                              *, session_key: str | None = None) -> tuple[int, str]: ...


NEIGHBOUR_FIELDS = ("before_id", "after_id", "prev_id", "next_id")
MOVE_KEPT_PLACE = "The items around that spot are no longer in Up Next, so this one stayed where it was."


class MoveNotice(str):
    """A neighbour move's reply; its facts travel with the receipt, so a retry repeats them (#9371).

    ``revision`` is the first queue revision that includes the move.
    """

    moved: bool
    revision: int | None

    def __new__(cls, message: str, moved: bool, revision: int | None = None) -> "MoveNotice":
        notice = super().__new__(cls, message)
        notice.moved, notice.revision = moved, revision
        return notice


def is_neighbour_move(body: dict) -> bool:
    """Whether a queue move names a neighbour instead of an absolute position."""
    return body.get("action", "queue_move") == "queue_move" and "ids" not in body and any(
        name in body for name in NEIGHBOUR_FIELDS)


def move_neighbours(body: dict) -> list[tuple[str, str]] | None:
    """The places a neighbour move accepts, best first; None when the request is malformed.

    The row named by ``before_id``/``after_id`` wins. If it has left the queue, the row on
    the other side of the drop is nearest, then the next one along.
    """
    given = {name: body[name] for name in NEIGHBOUR_FIELDS if body.get(name) is not None}
    if (("before_id" in given) == ("after_id" in given) or "position" in body
            or any(not isinstance(value, str) or not 1 <= len(value) <= 64 or value == body.get("id")
                   for value in given.values())):
        return None
    order = (("before_id", "prev_id", "next_id") if "before_id" in given
             else ("after_id", "next_id", "prev_id"))
    return [("before" if name in ("before_id", "next_id") else "after", given[name])
            for name in order if name in given]


@dataclass(frozen=True)
class QueueReply:
    status: int
    message: str
    queue_command_id: object = None
    conflict: bool = False
    error_code: str | None = None
    duplicate: dict | None = None
    moved: bool | None = None
    revision: int | None = None


def dispatch_queue_edit(host: PortalHost, participant_id: str, action: str,
                        body: dict, *, session_key: str | None = None) -> QueueReply | None:
    """Validate and execute queue edits; return ``None`` for other actions."""
    if action not in QUEUE_EDITS:
        return None
    if action in {"queue_add_key", "play_key"}:
        key = body.get("key")
        if not isinstance(key, str) or _SEARCH_KEY.fullmatch(key) is None:
            return QueueReply(400, "That search result is not valid")
        # Add-by-key is an idempotent, revision-checked queue edit: the host
        # resolves the opaque key and the receipt replays an identical request
        # (same command ID, same revision) after a successful add.
        status, message = host.execute_queue_command(
            participant_id, body, session_key=session_key)
        return QueueReply(status, message, body.get("queue_command_id"),
                          conflict=status == 409,
                          duplicate=getattr(message, "duplicate", None))
    if action in {"queue_remove", "queue_move"} and "ids" in body:
        ids = body["ids"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 1000
                or any(not isinstance(item, str) or not 1 <= len(item) <= 64 for item in ids)
                or len(set(ids)) != len(ids) or "id" in body or "position" in body
                or any(name in body for name in NEIGHBOUR_FIELDS)):
            return QueueReply(400, "Select between 1 and 1000 distinct queue items")
        if action == "queue_move" and body.get("direction") not in ("earlier", "later"):
            return QueueReply(400, "Queue move direction is invalid")
        # Resolve membership and revision on the authoritative host, after
        # checking the command receipt, so a replay survives a successful removal.
        status, message = host.execute_queue_command(
            participant_id, body, session_key=session_key)
        return QueueReply(status, message, body.get("queue_command_id"), conflict=status == 409)
    if action in {"queue_remove", "queue_move", "queue_next"}:
        item_id = body.get("id")
        if not isinstance(item_id, str) or not 1 <= len(item_id) <= 64:
            return QueueReply(404, "That queue item is no longer here",
                              error_code="room.queue_item_gone")
        # Do not consult the last published queue projection here. A successful
        # remove may already have disappeared from it, but its identical retry
        # must reach the participant-scoped command receipt. On a cache miss
        # the authoritative queue controller checks revision and membership.
    if action == "queue_move" and is_neighbour_move(body):
        if move_neighbours(body) is None:
            return QueueReply(400, "Name one other queue item to move before or after")
    elif action == "queue_move":
        position = body.get("position")
        if isinstance(position, bool) or not isinstance(position, int) or position < 0:
            return QueueReply(400, "Queue position must be a non-negative integer")
    status, message = host.execute_queue_command(
        participant_id, body, session_key=session_key)
    return QueueReply(status, message, body.get("queue_command_id"), conflict=status == 409,
                      error_code="room.queue_item_gone" if status == 404 and action != "queue_clear" else None,
                      moved=getattr(message, "moved", None), revision=getattr(message, "revision", None))


def acquisition_rows(jobs, session_key: str | None, capabilities: set[str], *, host: bool = False) -> list[dict]:
    """Project readable receipts without advertising mutations a guest cannot perform."""
    if jobs is None:
        return []
    return jobs.snapshot(session_key if "link:acquire" in capabilities else None, host=host)
