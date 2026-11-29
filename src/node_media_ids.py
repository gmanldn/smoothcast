"""Per-item sharing with scoped, expiring media ids for paired nodes (#355). Pure.

Only items the host explicitly shared get an id. An id is an HMAC over
(item, peer, expiry) so it works for exactly one peer, expires, and dies when
the item is unshared or the peer is revoked. Nothing here carries a path or URL.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import secrets
import threading

DEFAULT_TTL_S = 3600.0


class SharedMedia:
    def __init__(self, secret: bytes) -> None:
        self._secret = secret
        self._lock = threading.RLock()
        self._generations: dict[str, str] = {}
        self._items: dict[str, str] = {}      # item_key -> local ref (host-side only)
        self._revoked_peers: set[str] = set()

    def share(self, item_key: str, local_ref: str) -> None:
        with self._lock:
            if self._items.get(item_key) != local_ref:
                self._generations[item_key] = secrets.token_hex(16)
            self._items[item_key] = local_ref

    def unshare(self, item_key: str) -> None:
        with self._lock:
            self._items.pop(item_key, None)
            self._generations.pop(item_key, None)

    def revoke_peer(self, peer: str) -> None:
        with self._lock:
            self._revoked_peers.add(peer)

    def _sig(self, item_key: str, peer: str, expires: int) -> str:
        payload = json.dumps([item_key, peer, expires, self._generations.get(item_key)],
                             separators=(",", ":"), ensure_ascii=True).encode("ascii")
        return hmac.new(self._secret, payload, hashlib.sha256).hexdigest()[:24]

    def issue(self, item_key: str, peer: str, now: float, ttl: float = DEFAULT_TTL_S) -> str | None:
        with self._lock:
            if (not isinstance(item_key, str) or not isinstance(peer, str)
                    or not peer or len(peer) > 256 or len(item_key) > 256
                    or item_key not in self._items or peer in self._revoked_peers
                    or type(now) not in (int, float) or type(ttl) not in (int, float)
                    or not math.isfinite(now) or not math.isfinite(ttl)):
                return None
            expires = int(now + max(1.0, min(ttl, 24 * 3600.0)))
            return f"{item_key}.{expires}.{self._sig(item_key, peer, expires)}"

    def resolve(self, media_id: str, peer: str, now: float) -> tuple[str | None, str]:
        """(local_ref, "") for the host to open, or (None, reason). Never trusts a client path."""
        if (not isinstance(media_id, str) or len(media_id) > 512
                or not isinstance(peer, str) or not peer or len(peer) > 256
                or type(now) not in (int, float) or not math.isfinite(now)):
            return None, "Invalid media id."
        try:
            item_key, exp, sig = media_id.rsplit(".", 2)
            if len(sig) != 24 or any(ch not in "0123456789abcdef" for ch in sig):
                return None, "Invalid media id."
            expires = int(exp)
        except ValueError:
            return None, "Invalid media id."
        with self._lock:
            if peer in self._revoked_peers:
                return None, "Device was revoked."
            ref = self._items.get(item_key)
            if not ref:
                return None, "That item is no longer shared."
            if not hmac.compare_digest(sig, self._sig(item_key, peer, expires)):
                return None, "Invalid media id."
            if now >= expires:
                return None, "Link expired. Ask again."
            return ref, ""
