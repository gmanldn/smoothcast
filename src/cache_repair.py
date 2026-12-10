"""Self-repair decisions for the disposable media cache (#5156). Pure.

Given the result of an existing integrity check for one cache record, decide
what to do: serve, ignore, defer, wait, regenerate, fetch from an authorised
peer, or give up. Never serves unverified bytes, never touches originals,
uploads or active generations, coalesces per record and bounds retries.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading

MAX_ATTEMPTS = 3
BACKOFF_BASE = 30.0
BACKOFF_CAP = 3600.0
PROTECTED = frozenset({"original", "upload", "active_generation"})


@dataclass(frozen=True)
class Record:
    kind: str
    identity: str
    generation: int = 0
    readers: int = 0
    attempts: int = 0
    last_attempt: float = 0.0
    protected: str = ""

    @property
    def key(self):
        return (self.kind, self.identity, self.generation)


@dataclass(frozen=True)
class Check:
    status: str
    generation: int | None = None
    identity: str | None = None


@dataclass(frozen=True)
class Peer:
    name: str
    authorised: bool = False
    identity: str = ""


@dataclass(frozen=True)
class Decision:
    action: str
    invalidate: bool = False
    serve_stale: bool = False
    retry_at: float = 0.0
    peer: str = ""


def _backoff(attempts: int) -> float:
    return min(BACKOFF_CAP, BACKOFF_BASE * (2 ** max(0, attempts - 1)))


def decide(record: Record, check, *, now: float = 0.0, current_generation=None,
           peers=(), storage_ok: bool = True) -> Decision:
    if isinstance(check, Check) and check.status == "ok":
        return Decision("serve")
    if record.protected in PROTECTED:
        return Decision("ignore")
    if isinstance(check, Check):
        if check.identity is not None and check.identity != record.identity:
            return Decision("ignore")
        expected = current_generation if current_generation is not None else record.generation
        if check.generation is not None and check.generation != expected:
            return Decision("ignore")
    # Anything not positively verified (unknown status, no result) is treated as corrupt.
    if record.readers > 0:
        return Decision("defer")
    if record.attempts >= MAX_ATTEMPTS:
        return Decision("give_up", invalidate=True)
    if record.attempts:
        due = record.last_attempt + _backoff(record.attempts)
        if now < due:
            return Decision("wait", retry_at=due)
    if not storage_ok:
        return Decision("wait", invalidate=True, retry_at=now + _backoff(record.attempts + 1))
    for peer in peers:
        if peer.authorised and peer.identity == record.identity:
            return Decision("fetch", invalidate=True, peer=peer.name)
    return Decision("regenerate", invalidate=True)


class Inflight:
    """Coalesces concurrent repairs of the same record key."""

    def __init__(self):
        self._lock = threading.Lock()
        self._keys: set = set()

    def begin(self, record: Record) -> bool:
        with self._lock:
            if record.key in self._keys:
                return False
            self._keys.add(record.key)
            return True

    def end(self, record: Record) -> None:
        with self._lock:
            self._keys.discard(record.key)
