"""Verified sequential chunk failover between media replicas (#5149).

Pure policy: no sockets, threads, receivers or filesystem. The caller supplies
``fetch(replica, offset, length) -> bytes`` over the existing transport, the
immutable generation, and the expected per-chunk SHA-256 from the existing
source-identity authority. A chunk is returned only when its bytes match the
digest; unverified data is never exposed. Equivalence is never inferred from
filename, title or length alone.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Callable, Optional, Sequence

DEFAULT_MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Replica:
    node_id: str
    generation: str
    size: int
    grant_expires_at: float


@dataclass(frozen=True)
class ChunkResult:
    ok: bool
    data: bytes = b""
    source: Optional[str] = None
    attempts: int = 0
    reason: str = ""


@dataclass(frozen=True)
class RangeResult:
    ok: bool
    data: bytes = b""
    attempts: int = 0
    reason: str = ""
    failed_chunk: Optional[int] = None


Fetch = Callable[[Replica, int, int], bytes]


def _eligible(replica: Replica, generation: str, size: int, now: float) -> bool:
    return (replica.generation == generation and replica.size == size
            and replica.grant_expires_at > now)


def fetch_chunk(replicas: Sequence[Replica], *, generation: str, size: int,
                offset: int, length: int, expected_sha256: str, fetch: Fetch,
                now: float, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> ChunkResult:
    """Try eligible replicas in order; at most ``max_attempts`` fetches."""
    attempts = 0
    for replica in replicas:
        if not _eligible(replica, generation, size, now):
            continue
        if attempts >= max_attempts:
            return ChunkResult(False, attempts=attempts, reason="attempts_exhausted")
        attempts += 1
        try:
            data = fetch(replica, offset, length)
        except (OSError, TimeoutError):
            continue
        if (isinstance(data, (bytes, bytearray)) and len(data) == length
                and hashlib.sha256(data).hexdigest() == expected_sha256):
            return ChunkResult(True, bytes(data), replica.node_id, attempts)
    return ChunkResult(False, attempts=attempts, reason="no_verified_replica")


def fetch_range(replicas: Sequence[Replica], *, generation: str, size: int,
                chunk_size: int, chunk_sha256: Sequence[str], fetch: Fetch,
                now: float, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> RangeResult:
    """Assemble the whole object chunk by chunk; stop at the first failure.

    A source that failed a chunk is not retried for later chunks. On failure
    ``data`` holds only the verified prefix.
    """
    live = list(replicas)
    out = bytearray()
    attempts = 0
    for index, digest in enumerate(chunk_sha256):
        offset = index * chunk_size
        got = fetch_chunk(live, generation=generation, size=size, offset=offset,
                          length=min(chunk_size, size - offset),
                          expected_sha256=digest, fetch=fetch, now=now,
                          max_attempts=max_attempts)
        attempts += got.attempts
        if not got.ok:
            return RangeResult(False, bytes(out), attempts, got.reason, index)
        out += got.data
        # Replicas ahead of the one that served this chunk failed or were
        # ineligible; keep the server and the untried remainder.
        live = live[[r.node_id for r in live].index(got.source):]
    return RangeResult(True, bytes(out), attempts)
