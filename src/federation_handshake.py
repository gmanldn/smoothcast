"""Bounded unauthenticated transport admission; no socket ownership or I/O.

One shared instance per gateway, before SSH/TLS negotiation or worker creation.
Tokens are local opaque handles, never wire credentials. The transport must
close expired sockets and release their slots only after actual cleanup, or
atomically transfer a successful connection to a bounded authenticated pool.
"""
from __future__ import annotations

from collections.abc import Callable
import ipaddress
import math
import threading
import time

MAX_HANDSHAKES = 16
MAX_PER_SOURCE = 4
HANDSHAKE_SECONDS = 10.0


def _peer(source: object) -> str | None:
    if not isinstance(source, str) or len(source) > 45 or "%" in source:
        return None
    try:
        address = ipaddress.ip_address(source)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


class HandshakeSlots:
    """Atomic admission and monotonic deadlines for untrusted connections."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._last_now = -math.inf
        self._clock_fault = False
        self._slots: dict[object, tuple[str, float]] = {}

    def _now(self) -> float | None:
        now = self._clock()
        if self._clock_fault or not math.isfinite(now) or now < self._last_now:
            self._clock_fault = True
            return None
        self._last_now = now
        return now

    def acquire(self, source: object) -> object | None:
        """Reserve before creating a handshake worker; source is socket peer IP."""
        peer = _peer(source)
        if peer is None:
            return None
        with self._lock:
            now = self._now()
            if now is None or not math.isfinite(now + HANDSHAKE_SECONDS):
                return None
            if len(self._slots) >= MAX_HANDSHAKES:
                return None
            if sum(ip == peer for ip, _ in self._slots.values()) >= MAX_PER_SOURCE:
                return None
            token = object()
            self._slots[token] = (peer, now + HANDSHAKE_SECONDS)
            return token

    def active(self, token: object) -> bool:
        """A timed-out or unknown token cannot advance an enrolment."""
        if type(token) is not object:
            return False
        with self._lock:
            now = self._now()
            slot = self._slots.get(token)
            return now is not None and slot is not None and now < slot[1]

    def expired(self) -> tuple[object, ...]:
        """Return handles to cancel, without freeing their underlying capacity."""
        with self._lock:
            now = self._now()
            return tuple(token for token, (_, deadline) in self._slots.items()
                         if now is None or now >= deadline)

    def release(self, token: object) -> bool:
        """Release after socket teardown or bounded authenticated handoff only."""
        if type(token) is not object:
            return False
        with self._lock:
            return self._slots.pop(token, None) is not None
