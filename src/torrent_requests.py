"""Bounded duplicate critical requests, loser cancellation and rarest-first fill (#8192).

Pure policy, no network or clock: callers pass ``now``. A critical block (needed by a decoder
read or seek) may be requested from at most ``MAX_COPIES`` distinct peers, and a duplicate is
only issued once the first request is older than ``dup_after`` seconds. When one copy lands,
the others are returned as losers to cancel; bytes from a loser that ignores the cancel are
counted as duplicate waste. Background fill finishes started pieces, then takes the rarest.
"""
from __future__ import annotations

import math

MAX_COPIES = 2
DUP_AFTER_S = 0.75
MAX_TRACKED = 8192


class RequestBook:
    def __init__(self, block_bytes: int = 16384, max_copies: int = MAX_COPIES,
                 dup_after: float = DUP_AFTER_S, max_tracked: int = MAX_TRACKED):
        if (type(block_bytes) is not int or block_bytes <= 0
                or type(max_copies) is not int or not 1 <= max_copies <= MAX_COPIES
                or type(max_tracked) is not int or not 1 <= max_tracked <= MAX_TRACKED
                or not math.isfinite(dup_after) or dup_after < 0):
            raise ValueError("invalid request bounds")
        self.block_bytes = block_bytes
        self.max_copies = max_copies
        self.dup_after = dup_after
        self.max_tracked = max_tracked
        self._tracked = 0
        self._out: dict[object, dict[str, float]] = {}   # block -> peer -> sent time
        self._cancelled: set[tuple[object, str]] = set()  # cancel sent, peer may still reply
        self.duplicate_bytes = 0

    def copies(self, block) -> int:
        return len(self._out.get(block, ()))

    def outstanding(self, peer: str) -> int:
        return sum(1 for peers in self._out.values() if peer in peers)

    def request(self, block, peer: str, now: float) -> bool:
        # Do not reuse a cancelled wire identity until its reply arrives, the
        # transport proves cancellation, or that connection is dropped.
        if self._tracked >= self.max_tracked or (block, peer) in self._cancelled:
            return False
        peers = self._out.setdefault(block, {})
        if peer in peers or len(peers) >= self.max_copies:
            return False
        peers[peer] = now
        self._tracked += 1
        return True

    def duplicates(self, critical, peers, now: float, depth) -> list[tuple[object, str]]:
        """Duplicate (block, peer) pairs to send: old, under-copied, to peers with spare depth."""
        used: dict[str, int] = {}
        plan = []
        seen = set()
        peers = tuple(dict.fromkeys(peers))
        for block in critical:
            if self._tracked + len(plan) >= self.max_tracked:
                break
            if block in seen:
                continue
            seen.add(block)
            sent = self._out.get(block)
            if not sent or len(sent) >= self.max_copies or now - min(sent.values()) < self.dup_after:
                continue
            for peer in peers:
                if (peer in sent or (block, peer) in self._cancelled
                        or self.outstanding(peer) + used.get(peer, 0) >= depth(peer)):
                    continue
                used[peer] = used.get(peer, 0) + 1
                plan.append((block, peer))
                break
        return plan

    def complete(self, block, peer: str) -> list[str]:
        """A copy arrived. Returns the losing peers to cancel; a late loser is waste."""
        if (block, peer) in self._cancelled:
            self._cancelled.remove((block, peer))
            self._tracked -= 1
            self.duplicate_bytes += self.block_bytes
            return []
        peers = self._out.get(block)
        if peers is None or peer not in peers:
            return []
        del self._out[block]
        self._tracked -= 1
        losers = [p for p in peers if p != peer]
        self._cancelled.update((block, p) for p in losers)
        return losers

    def cancel_blocks(self, blocks) -> list[tuple[object, str]]:
        """Retire obsolete wire requests after a seek; caller sends each cancel.

        Pass only blocks no remaining reader needs. Tombstones retain their
        capacity until settled. A transport must drop unresponsive connections
        rather than falsely acknowledge a cancel to reclaim capacity.
        """
        cancels = []
        for block in blocks:
            for peer in self._out.pop(block, {}):
                key = (block, peer)
                self._cancelled.add(key)
                cancels.append(key)
        return cancels

    def cancelled(self, block, peer: str) -> None:
        """Transport proves no reply is possible (not merely cancel sent)."""
        key = (block, peer)
        if key in self._cancelled:
            self._cancelled.remove(key)
            self._tracked -= 1

    def drop_peer(self, peer: str) -> list[object]:
        """Peer gone or stalled: blocks left with no copy are returned for re-request."""
        orphaned = []
        for block in list(self._out):
            peers = self._out[block]
            if peer in peers:
                del peers[peer]
                self._tracked -= 1
                if not peers:
                    del self._out[block]
                    orphaned.append(block)
        retired = {c for c in self._cancelled if c[1] == peer}
        self._cancelled.difference_update(retired)
        self._tracked -= len(retired)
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
