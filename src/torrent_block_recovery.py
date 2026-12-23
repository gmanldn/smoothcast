"""Hash-verified block recovery and evidence-only bad-peer isolation (#8195).

Pure, I/O-free policy.  Blocks are accepted only if they were requested from
that peer; a piece is exposed (``verify`` returns bytes) only after its hash
matches.  A failed piece is re-fetched with the contributing peers rotated out.
A peer is blamed only on evidence: it was the sole contributor to a failed
piece, or its block digest differs from the block of a later verified copy.
Mixed-source failures never ban anyone on their own.
"""
from __future__ import annotations

import hashlib
import hmac
import threading
from typing import Callable, Dict, List, Optional, Set, Tuple

Verifier = Callable[[bytes], bool]


def make_verifier(expected: bytes) -> Verifier:
    """BitTorrent v1 (SHA-1, 20 bytes) or v2 (SHA-256, 32 bytes) piece check."""
    algo = {20: hashlib.sha1, 32: hashlib.sha256}.get(len(expected))
    if algo is None:
        raise ValueError("expected hash must be 20 (v1) or 32 (v2) bytes")
    return lambda data: hmac.compare_digest(algo(data).digest(), expected)


class PieceRecovery:
    def __init__(self, piece_len: int, block_len: int = 16384,
                 max_attempts: int = 4, max_inflight_bytes: int = 4 << 20,
                 max_peer_queue: int = 16, max_violations: int = 3) -> None:
        if piece_len <= 0 or block_len <= 0:
            raise ValueError("lengths must be positive")
        self.piece_len = piece_len
        self.block_len = block_len
        self.max_attempts = max_attempts
        self.max_inflight_bytes = max_inflight_bytes
        self.max_peer_queue = max_peer_queue
        self.max_violations = max_violations
        self._violations: Dict[str, int] = {}
        self._pending: Dict[Tuple[str, int], int] = {}  # (peer, block) -> size
        self._got: Dict[int, Tuple[str, bytes]] = {}  # block -> (peer, data)
        self._history: Dict[int, Dict[str, str]] = {}  # block -> peer -> digest
        self._attempts = 0
        self._tried: Set[str] = set()
        self.quarantined: Set[str] = set()

    @property
    def blocks(self) -> int:
        return -(-self.piece_len // self.block_len)

    def _size(self, block: int) -> int:
        return min(self.block_len, self.piece_len - block * self.block_len)

    @property
    def inflight_bytes(self) -> int:
        return sum(self._pending.values())

    def request(self, peer: str, block: int) -> bool:
        """Reserve a request; False when bounded, quarantined or redundant."""
        if peer in self.quarantined or not 0 <= block < self.blocks:
            return False
        if block in self._got or any(b == block for _, b in self._pending):
            return False
        if sum(1 for p, _ in self._pending if p == peer) >= self.max_peer_queue:
            return False
        if self.inflight_bytes + self._size(block) > self.max_inflight_bytes:
            return False
        self._pending[(peer, block)] = self._size(block)
        return True

    def cancel(self, peer: str) -> None:
        for key in [k for k in self._pending if k[0] == peer]:
            del self._pending[key]

    def receive(self, peer: str, block: int, data: bytes) -> str:
        """Return 'ok' or a rejection reason; rejected data is discarded."""
        if not 0 <= block < self.blocks:
            return self._violate(peer, "out-of-range")
        if (peer, block) not in self._pending:
            return self._violate(peer, "unsolicited")
        if len(data) != self._size(block):
            del self._pending[(peer, block)]
            return self._violate(peer, "bad-length")
        del self._pending[(peer, block)]
        self._got[block] = (peer, bytes(data))
        self._history.setdefault(block, {})[peer] = hashlib.sha256(data).hexdigest()
        return "ok"

    def _violate(self, peer: str, reason: str) -> str:
        """Count a protocol violation; repeated ones quarantine only that peer."""
        n = self._violations[peer] = self._violations.get(peer, 0) + 1
        if n >= self.max_violations:
            self.quarantined.add(peer)
            self.cancel(peer)
        return reason

    def complete(self) -> bool:
        return len(self._got) == self.blocks

    def verify(self, check: Verifier) -> Tuple[str, Optional[bytes]]:
        """Return ('ok', data), ('retry', None), ('failed', None) or ('incomplete', None)."""
        if not self.complete():
            return "incomplete", None
        data = b"".join(self._got[i][1] for i in range(self.blocks))
        contributors = {p for p, _ in self._got.values()}
        if check(data):
            self._blame_against(self._got)
            return "ok", data
        self._attempts += 1
        self._tried |= contributors
        if len(contributors) == 1:
            self.quarantined |= contributors
        self._got = {}
        self._pending.clear()
        return ("failed" if self._attempts >= self.max_attempts else "retry"), None

    def _blame_against(self, good: Dict[int, Tuple[str, bytes]]) -> None:
        for block, (_, data) in good.items():
            ref = hashlib.sha256(data).hexdigest()
            for peer, digest in self._history.get(block, {}).items():
                if digest != ref:
                    self.quarantined.add(peer)

    def preferred_peers(self, peers: List[str]) -> List[str]:
        """Untried peers first, so a refetch differs from the failed mix."""
        ok = [p for p in peers if p not in self.quarantined]
        return [p for p in ok if p not in self._tried] + [p for p in ok if p in self._tried]


class DiskReadBudget:
    """Bound bytes of concurrent piece reads (slow disk / exhaustion guard)."""

    def __init__(self, max_bytes: int = 8 << 20) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self.max_bytes = max_bytes
        self._used = 0
        self._lock = threading.Lock()

    @property
    def used(self) -> int:
        return self._used

    def acquire(self, n: int) -> bool:
        """Reserve ``n`` bytes; False (caller defers) when over budget."""
        if n <= 0:
            return False
        with self._lock:
            if self._used + n > self.max_bytes:
                return False
            self._used += n
            return True

    def release(self, n: int) -> None:
        with self._lock:
            self._used = max(0, self._used - n)


def recover_piece(piece_len: int, peers: List[str], fetch: Callable[[str, int], Optional[bytes]],
                  check: Verifier, **bounds) -> Tuple[Optional[bytes], Set[str]]:
    """Drive PieceRecovery over ``fetch(peer, block)``; return (data|None, isolated peers).

    Each retry prefers peers not yet tried, so a bad block is re-requested elsewhere.
    """
    rec = PieceRecovery(piece_len, **bounds)
    while True:
        order = rec.preferred_peers(peers)
        if not order:
            return None, set(rec.quarantined)
        for block in range(rec.blocks):
            for peer in order:
                if rec.request(peer, block):
                    data = fetch(peer, block)
                    if data is not None and rec.receive(peer, block, data) == "ok":
                        break
                    rec.cancel(peer)
        state, data = rec.verify(check)
        if state == "ok":
            return data, set(rec.quarantined)
        if state != "retry":
            return None, set(rec.quarantined)
