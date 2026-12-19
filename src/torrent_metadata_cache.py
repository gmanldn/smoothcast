"""Verified torrent metainfo cache with coalesced resolution and expiring peers (#8194).

Durable content metadata (raw info dictionary, verified by SHA-1 against the canonical
infohash) is kept apart from volatile peer observations, which expire and carry provenance.
No network and no threads here: the caller supplies the ``fetch`` callable.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

from magnet_catalogue import identity

MAX_INFO_BYTES = 8 * 1024 * 1024
MAX_METADATA = 64
MAX_PEERS = 50
PEER_TTL = 900.0


def canonical(value: object) -> str | None:
    raw = identity(value)
    return raw.hex() if raw is not None else None


class MetadataCache:
    def __init__(self, *, size: int = MAX_METADATA, peer_ttl: float = PEER_TTL,
                 clock=time.monotonic):
        self.size, self.peer_ttl, self.clock = size, peer_ttl, clock
        self._info: OrderedDict[str, bytes] = OrderedDict()
        self._peers: dict[str, dict[tuple, tuple[float, str]]] = {}
        self._inflight: dict[str, dict] = {}
        self._lock = threading.Lock()

    @staticmethod
    def verified(infohash: str, info: object) -> bool:
        return (isinstance(info, (bytes, bytearray)) and 0 < len(info) <= MAX_INFO_BYTES
                and hashlib.sha1(bytes(info)).hexdigest() == infohash)

    def get(self, value: object) -> bytes | None:
        key = canonical(value)
        with self._lock:
            if key is None or key not in self._info:
                return None
            self._info.move_to_end(key)
            return self._info[key]

    def resolve(self, value: object, fetch, *, wait: float = 30.0) -> bytes | None:
        """Return verified info bytes; concurrent callers share one ``fetch(infohash)``."""
        key = canonical(value)
        if key is None:
            return None
        with self._lock:
            if key in self._info:
                self._info.move_to_end(key)
                return self._info[key]
            slot = self._inflight.get(key)
            leader = slot is None
            if leader:
                slot = self._inflight[key] = {"done": threading.Event(), "info": None}
        if not leader:
            slot["done"].wait(wait)
            return slot["info"]
        try:
            info = fetch(key)
            if self.verified(key, info):
                slot["info"] = bytes(info)
                with self._lock:
                    self._info[key] = slot["info"]
                    while len(self._info) > self.size:
                        self._info.popitem(last=False)
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            slot["done"].set()
        return slot["info"]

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
