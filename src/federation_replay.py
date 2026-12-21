"""Site-scoped command replay and target-authority guard; pure, no I/O.

Identity is (site_id, node_id): equal hostnames or overlapping private
addresses on different LANs never collide. A command is accepted once,
duplicates replay the first verdict, and a target's authority only moves
forward, so stale or out-of-order events cannot reclaim a target.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import threading

MAX_COMMANDS = 1024  # Bounded replay memory; oldest verdicts evicted first.
MAX_TARGETS = 256
MAX_ID = 128

ACCEPTED, DUPLICATE, STALE, INVALID = "accepted", "duplicate", "stale", "invalid"


@dataclass(frozen=True)
class Verdict:
    status: str
    apply: bool  # True only for the first accepted delivery.


def _ident(value: object) -> bool:
    return type(value) is str and 0 < len(value) <= MAX_ID


class ReplayGuard:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._authority: OrderedDict[tuple[str, str], int] = OrderedDict()

    def admit(self, site_id: object, node_id: object, command_id: object,
              target: object, generation: object) -> Verdict:
        """Decide one remote command for an explicit (room-local) target."""
        if not (_ident(site_id) and _ident(node_id) and _ident(command_id)
                and _ident(target) and type(generation) is int
                and 0 <= generation < 1 << 53):
            return Verdict(INVALID, False)
        ckey = (site_id, node_id, command_id)
        with self._lock:
            if ckey in self._seen:
                self._seen.move_to_end(ckey)
                return Verdict(DUPLICATE, False)
            current = self._authority.get((site_id, target), -1)
            if generation < current:
                return Verdict(STALE, False)
            self._authority[(site_id, target)] = generation
            self._authority.move_to_end((site_id, target))
            self._seen[ckey] = ACCEPTED
            while len(self._seen) > MAX_COMMANDS:
                self._seen.popitem(last=False)
            while len(self._authority) > MAX_TARGETS:
                self._authority.popitem(last=False)
            return Verdict(ACCEPTED, True)

    def revoke_site(self, site_id: object) -> None:
        """Drop all state for a revoked site; a rejoin starts clean."""
        with self._lock:
            for k in [k for k in self._seen if k[0] == site_id]:
                del self._seen[k]
            for k in [k for k in self._authority if k[0] == site_id]:
                del self._authority[k]
