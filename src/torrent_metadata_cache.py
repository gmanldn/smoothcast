"""Verified torrent metainfo cache with coalesced resolution and expiring peers (#8194).

Durable content metadata (raw info dictionary, verified by SHA-1 against the canonical
infohash) is kept apart from volatile peer observations, which expire and carry provenance.
No network and no threads here: the caller supplies the ``fetch`` callable.
"""
from __future__ import annotations

import base64
import hashlib
import re
import threading
import time
from concurrent.futures import Future
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import task_runtime
from store import replace_bytes

MAX_INFO_BYTES = 8 * 1024 * 1024
MAX_METADATA = 64
MAX_PEERS = 50
PEER_TTL = 900.0
MAX_DISK_ENTRIES = 256
DISK_SUFFIX = ".info"



def identity(value: object) -> bytes | None:
    """Canonical v1 identity only; never accept a raw URI or tracker parameters."""
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"[0-9a-fA-F]{40}", value):
        return bytes.fromhex(value)
    if re.fullmatch(r"[a-zA-Z2-7]{32}", value):
        return base64.b32decode(value.upper())
    return None

@dataclass(frozen=True)
class PeerAuth:
    """Caller-supplied facts about a mesh peer; the gate never does I/O or lookups.

    ``authenticated``: identity proven by the existing mesh peer admission.
    ``room_member``: peer belongs to the room the host policy covers. Guests are
    ordinary members (guest parity); ``blocked`` is the host-only moderation veto.
    """
    peer_id: str = ""
    authenticated: bool = False
    room_member: bool = False
    blocked: bool = False


AuthGate = Callable[[PeerAuth, str], bool]


def default_gate(peer: PeerAuth, infohash: str) -> bool:
    """Default deny: only authenticated, unblocked room members may be served or contribute."""
    return bool(peer.peer_id and peer.authenticated and peer.room_member and not peer.blocked)


def default_persist_dir() -> Path:
    from paths import data_dir
    return data_dir() / "torrent-metadata"


def canonical(value: object) -> str | None:
    raw = identity(value)
    return raw.hex() if raw is not None else None


class MetadataCache:
    def __init__(self, *, size: int = MAX_METADATA, peer_ttl: float = PEER_TTL,
                 clock=time.monotonic, persist_dir: Path | str | None = None,
                 max_disk: int = MAX_DISK_ENTRIES,
                 gate: AuthGate = default_gate):
        self.size, self.peer_ttl, self.clock = size, peer_ttl, clock
        self.persist_dir = Path(persist_dir) if persist_dir is not None else None
        self.max_disk = max_disk
        self.gate = gate
        self._stats = {"hits": 0, "misses": 0, "disk_hits": 0, "disk_dropped": 0, "denied": 0,
                       "resolves": 0, "resolve_failures": 0,
                       "resolve_ms_total": 0.0, "resolve_ms_max": 0.0,
                       "resolve_ms_last": 0.0}
        self._info: OrderedDict[str, bytes] = OrderedDict()
        self._peers: dict[str, dict[tuple, tuple[float, str]]] = {}
        self._inflight: dict[str, dict] = {}
        self._flights: dict[str, Future] = {}
        self._lock = threading.Lock()

    @staticmethod
    def verified(infohash: str, info: object) -> bool:
        return (isinstance(info, (bytes, bytearray)) and 0 < len(info) <= MAX_INFO_BYTES
                and hashlib.sha1(bytes(info)).hexdigest() == infohash)

    def get(self, value: object) -> bytes | None:
        key = canonical(value)
        if key is None:
            return None
        with self._lock:
            info = self._lookup(key)
            self._stats["hits" if info is not None else "misses"] += 1
            return info

    def _lookup(self, key: str) -> bytes | None:
        """Memory then disk; caller holds the lock. Disk entries are re-verified."""
        if key in self._info:
            self._info.move_to_end(key)
            return self._info[key]
        info = self._load(key)
        if info is not None:
            self._stats["disk_hits"] += 1
            self._remember(key, info)
        return info

    def _remember(self, key: str, info: bytes) -> None:
        self._info[key] = info
        self._info.move_to_end(key)
        while len(self._info) > self.size:
            self._info.popitem(last=False)

    def _path(self, key: str) -> Path | None:
        return self.persist_dir / (key + DISK_SUFFIX) if self.persist_dir else None

    def _load(self, key: str) -> bytes | None:
        path = self._path(key)
        if path is None:
            return None
        try:
            if path.stat().st_size > MAX_INFO_BYTES:
                raise ValueError("oversized")
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            data = b""
        if self.verified(key, data):
            return data
        self._stats["disk_dropped"] += 1
        try:
            path.unlink()
        except OSError:
            pass
        return None

    def _persist(self, key: str, info: bytes) -> None:
        path = self._path(key)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            replace_bytes(path, info, durable=False)
            files = sorted(path.parent.glob("*" + DISK_SUFFIX),
                           key=lambda f: f.stat().st_mtime)
            for old in files[:max(0, len(files) - self.max_disk)]:
                old.unlink()
        except OSError:
            pass

    def _allowed(self, peer: object, key: str) -> bool:
        try:
            ok = isinstance(peer, PeerAuth) and bool(self.gate(peer, key))
        except Exception:  # noqa: BLE001 - a failing policy denies
            ok = False
        if not ok:
            with self._lock:
                self._stats["denied"] += 1
        return ok

    def serve(self, value: object, peer: PeerAuth) -> bytes | None:
        """Cached info for an authorised mesh peer; denied or unknown peers get None."""
        key = canonical(value)
        if key is None or not self._allowed(peer, key):
            return None
        return self.get(key)

    def contribute(self, value: object, info: object, peer: PeerAuth) -> bool:
        """Accept peer-supplied info only if authorised and SHA-1 verified against the hash."""
        key = canonical(value)
        if key is None or not self.verified(key, info) or not self._allowed(peer, key):
            return False
        with self._lock:
            self._remember(key, bytes(info))
        self._persist(key, bytes(info))
        return True

    def snapshot(self) -> dict:
        """Bounded counters: hit/miss totals and resolve latency in milliseconds."""
        with self._lock:
            out = dict(self._stats)
            out["entries"] = len(self._info)
            n = out["resolves"]
            out["resolve_ms_avg"] = out["resolve_ms_total"] / n if n else 0.0
            return out

    def resolve(self, value: object, fetch, *, wait: float = 30.0) -> bytes | None:
        """Return verified info bytes; concurrent callers share one ``fetch(infohash)``."""
        key = canonical(value)
        if key is None:
            return None
        with self._lock:
            info = self._lookup(key)
            if info is not None:
                self._stats["hits"] += 1
                return info
            self._stats["misses"] += 1
            slot = self._inflight.get(key)
            leader = slot is None
            if leader:
                slot = self._inflight[key] = {"done": threading.Event(), "info": None}
        if not leader:
            slot["done"].wait(wait)
            return slot["info"]
        started = self.clock()
        try:
            info = fetch(key)
            if self.verified(key, info):
                slot["info"] = bytes(info)
                with self._lock:
                    self._remember(key, slot["info"])
                self._persist(key, slot["info"])
        finally:
            ms = max(0.0, (self.clock() - started) * 1000.0)
            with self._lock:
                st = self._stats
                st["resolves"] += 1
                st["resolve_failures"] += slot["info"] is None
                st["resolve_ms_total"] += ms
                st["resolve_ms_max"] = max(st["resolve_ms_max"], ms)
                st["resolve_ms_last"] = ms
                self._inflight.pop(key, None)
            slot["done"].set()
        return slot["info"]

    def discover(self, value: object, fetch, *, runtime: task_runtime.Runtime | None = None,
                 wait: float = 30.0, work_class: str = "network") -> bytes | None:
        """Resolve off-thread; concurrent callers for one infohash share one runtime task.

        The first caller submits ``resolve`` to the task runtime under a ``wait``-second scope;
        later callers join that future and give up (``None``) at their own deadline without
        cancelling it. A closed runtime yields ``None``.
        """
        key = canonical(value)
        if key is None:
            return None
        info = self.get(key)
        if info is not None:
            return info
        rt = runtime or task_runtime.shared()
        with self._lock:
            future = self._flights.get(key)
            if future is None:
                future = rt.submit(work_class, rt.scope(wait),
                                   lambda scope: self.resolve(key, fetch, wait=wait))
                if future is None:
                    return None
                self._flights[key] = future
                future.add_done_callback(lambda f: self._end_flight(key, f))
        try:
            return future.result(wait)
        except Exception:  # noqa: BLE001 - timeout, cancel or fetch error all mean no verified metadata
            return None

    def _end_flight(self, key: str, future: Future) -> None:
        with self._lock:
            if self._flights.get(key) is future:
                del self._flights[key]

    def observe_peers(self, value: object, peers, provenance: str) -> int:
        key = canonical(value)
        if key is None:
            return 0
        now = self.clock()
        with self._lock:
            book = self._peers.setdefault(key, {})
            for peer in peers:
                book[(str(peer[0]), int(peer[1]))] = (now, str(provenance))
            for peer in sorted(book, key=lambda p: book[p][0], reverse=True)[MAX_PEERS:]:
                del book[peer]
            return len(book)

    def peers(self, value: object) -> list[dict]:
        """Unexpired observations only; stale entries are dropped, never reported live."""
        key = canonical(value)
        now = self.clock()
        with self._lock:
            book = self._peers.get(key or "", {})
            for peer in [p for p, (t, _) in book.items() if now - t >= self.peer_ttl]:
                del book[peer]
            return [{"host": h, "port": p, "observed_age": now - t, "provenance": src}
                    for (h, p), (t, src) in book.items()]
