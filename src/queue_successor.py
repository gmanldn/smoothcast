"""Remember which item followed a queue item that was removed (#5990).

Removing the playing item lets playback continue, but the item is no longer in
Up Next, so "what follows it" would be unknowable when it finishes. The room
notes the successor at removal time; the finish plan consults it.
"""
from __future__ import annotations

from collections.abc import Sequence

LIMIT = 16


class SuccessorMemory:
    def __init__(self, limit: int = LIMIT) -> None:
        self._limit = limit
        self._successor: dict[str, str | None] = {}

    def note(self, before: Sequence[str], after: Sequence[str]) -> None:
        """Record, for each item that left the queue, the next surviving item that followed it."""
        survivors = set(after)
        for index, item in enumerate(before):
            if item in survivors:
                continue
            following = next((other for other in before[index + 1:] if other in survivors), None)
            self._successor.pop(item, None)
            self._successor[item] = following
            while len(self._successor) > self._limit:
                self._successor.pop(next(iter(self._successor)))

    def after(self, item: str | None, queue: Sequence[str]) -> str | None:
        """The remembered successor of a removed *item* that is still queued (else None)."""
        if not item or item in queue:
            return None
        current, hops = item, 0
        while hops <= self._limit:
            current = self._successor.get(current)
            if current is None or current in queue:
                return current
            hops += 1
        return None


def removed_successor(host: object, item: str | None) -> str | None:
    """The successor of *item* if it was removed from *host*'s queue while playing."""
    memory = getattr(getattr(host, "_room_service", None), "successors", None)
    return memory.after(item, list(host.queue)) if memory is not None and item else None
