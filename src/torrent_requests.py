"""Bounded duplicate critical requests, loser cancellation and rarest-first fill (#8192).

Pure policy, no network or clock: callers pass ``now``. A critical block (needed by a decoder
read or seek) may be requested from at most ``MAX_COPIES`` distinct peers, and a duplicate is
only issued once the first request is older than ``dup_after`` seconds. When one copy lands,
the others are returned as losers to cancel; bytes from a loser that ignores the cancel are
counted as duplicate waste. Background fill finishes started pieces, then takes the rarest.
"""
from __future__ import annotations

MAX_COPIES = 2
DUP_AFTER_S = 0.75


class RequestBook:
    def __init__(self, block_bytes: int = 16384, max_copies: int = MAX_COPIES,
                 dup_after: float = DUP_AFTER_S):
        self.block_bytes = block_bytes
        self.max_copies = max(1, max_copies)
        self.dup_after = dup_after
        self._out: dict[object, dict[str, float]] = {}   # block -> peer -> sent time
        self._cancelled: set[tuple[object, str]] = set()  # cancel sent, peer may still reply
        self.duplicate_bytes = 0

    def copies(self, block) -> int:
        return len(self._out.get(block, ()))

    def outstanding(self, peer: str) -> int:
        return sum(1 for peers in self._out.values() if peer in peers)

    def request(self, block, peer: str, now: float) -> bool:
        peers = self._out.setdefault(block, {})
        if peer in peers or len(peers) >= self.max_copies:
            if not peers:
                del self._out[block]
            return False
        peers[peer] = now
        return True

    def duplicates(self, critical, peers, now: float, depth) -> list[tuple[object, str]]:
        """Duplicate (block, peer) pairs to send: old, under-copied, to peers with spare depth."""
        used: dict[str, int] = {}
        plan = []
        for block in critical:
            sent = self._out.get(block)
            if not sent or len(sent) >= self.max_copies or now - min(sent.values()) < self.dup_after:
                continue
            for peer in peers:
                if peer in sent or self.outstanding(peer) + used.get(peer, 0) >= depth(peer):
                    continue
                used[peer] = used.get(peer, 0) + 1
                plan.append((block, peer))
                break
        return plan

    def complete(self, block, peer: str) -> list[str]:
        """A copy arrived. Returns the losing peers to cancel; a late loser is waste."""
        if (block, peer) in self._cancelled:
            self._cancelled.discard((block, peer))
            self.duplicate_bytes += self.block_bytes
            return []
        peers = self._out.pop(block, None)
        if peers is None or peer not in peers:
            return []
        losers = [p for p in peers if p != peer]
        self._cancelled.update((block, p) for p in losers)
        return losers

    def cancelled(self, block, peer: str) -> None:
        """Peer honoured the cancel: no reply is coming, so no waste."""
        self._cancelled.discard((block, peer))

    def drop_peer(self, peer: str) -> list[object]:
        """Peer gone or stalled: blocks left with no copy are returned for re-request."""
        orphaned = []
        for block in list(self._out):
            if self._out[block].pop(peer, None) is not None and not self._out[block]:
                del self._out[block]
                orphaned.append(block)
        self._cancelled = {c for c in self._cancelled if c[1] != peer}
        return orphaned


def fill_order(have, availability: dict[int, int], missing: dict[int, int], count: int) -> list[int]:
    """Background pieces: finish started ones (fewest blocks missing), then rarest first.

    ``missing`` maps a started piece to its missing block count; ``availability`` maps piece to
    peers holding it. Pieces nobody holds are skipped.
    """
    started = sorted((m, p) for p, m in missing.items() if m > 0 and not have(p) and availability.get(p, 0) > 0)
    order = [p for _m, p in started]
    seen = set(order)
    rest = sorted((a, p) for p, a in availability.items() if a > 0 and p not in seen and not have(p))
    order += [p for _a, p in rest]
    return order[:max(0, count)]
