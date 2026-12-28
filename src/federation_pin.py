"""In-memory, default-closed room PIN verification; no network or session issuance.

The gateway must own one instance per room, across all ingress and rotations.
Only the local owner may call rotate/close. PIN success is NOT authentication:
SSH/TLS identity and device-key proof, and an atomic generation check at
credential issuance, remain mandatory. Never expose this object in diagnostics.
"""
from __future__ import annotations

from collections.abc import Callable
import hmac
import math
import secrets
import threading
import time
import unicodedata

from federation_policy import EnrolmentBudget, generate_pin, valid_pin

PIN_TTL_SECONDS = 86400


def _name_bytes(name: object) -> bytes | None:
    if (not isinstance(name, str) or not name.strip() or len(name) > 128
            or any(unicodedata.category(c).startswith("C") for c in name)):
        return None
    return name.encode("utf-8")


def _tag(key: bytes, name: bytes, pin: str) -> bytes:
    return hmac.digest(key, b"smoothcast:room-pin:v1\0" + name + b"\0" + pin.encode("ascii"),
                       "sha256")


class PinGate:
    """Local owner rotates a PIN; peers receive only success generation or None."""

    def __init__(self, room_name: str, *, clock: Callable[[], float] = time.monotonic) -> None:
        name = _name_bytes(room_name)
        if name is None:
            raise ValueError("invalid room name")
        self._name = name
        self._clock = clock
        self._budget = EnrolmentBudget(clock=clock)
        self._lock = threading.Lock()
        self._last_now = -math.inf
        self._generation = 0
        self._verifier: tuple[bytes, bytes, float] | None = None

    def _now(self) -> float | None:
        now = self._clock()
        if not math.isfinite(now) or now < self._last_now:
            return None
        self._last_now = now
        return now

    def rotate(self) -> str:
        """Local owner only: return new plaintext once, never retain it here."""
        with self._lock:
            now = self._now()
            if now is None or not math.isfinite(now + PIN_TTL_SECONDS):
                self._verifier = None
                raise ValueError("invalid enrolment clock")
            pin = generate_pin()
            key = secrets.token_bytes(32)
            self._generation += 1
            self._verifier = (key, _tag(key, self._name, pin), now + PIN_TTL_SECONDS)
            return pin

    def close(self) -> None:
        """Invalidate all pending PIN successes without resetting the budget."""
        with self._lock:
            self._verifier = None

    def check(self, source: object, name: object, pin: object) -> int | None:
        """Reserve before verification, then compare fixed-size keyed digests."""
        if not self._budget.reserve(source):
            return None
        encoded = _name_bytes(name)
        if encoded is None or not isinstance(pin, str) or not valid_pin(pin):
            return None
        with self._lock:
            now = self._now()
            if now is None or self._verifier is None:
                return None
            key, expected, expiry = self._verifier
            if now >= expiry:
                self._verifier = None
                return None
            if not hmac.compare_digest(expected, _tag(key, encoded, pin)):
                return None
            return self._generation

    def is_current(self, generation: object) -> bool:
        """Check pending generation; caller must serialize issuance with rotation."""
        with self._lock:
            now = self._now()
            if now is None or self._verifier is None:
                return False
            if now >= self._verifier[2]:
                self._verifier = None
                return False
            return type(generation) is int and generation == self._generation
