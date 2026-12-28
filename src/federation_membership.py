"""Room-local membership policy; no network, persistence or key verification.

Only the trusted transport adapter may supply a fingerprint derived from a
key whose possession it has verified on that connection. Never deserialize
Member handles or expose owner methods through the remote dispatcher.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import threading
import time

from federation_pin import PinGate
from federation_policy import Role, capability_allowed

MAX_MEMBERS = 256  # Total distinct admitted keys per open-room lifetime.


@dataclass(frozen=True, eq=False, repr=False)
class Member:
    fingerprint: bytes
    role: Role


def _valid_key(value: object) -> bool:
    return type(value) is bytes and len(value) == 32


class RoomMembership:
    """Own PIN gate and membership under one lock, per admitting room."""

    def __init__(self, room_name: str, *, clock: Callable[[], float] = time.monotonic):
        self._pin = PinGate(room_name, clock=clock)
        self._lock = threading.Lock()
        self._members: dict[bytes, Member] = {}
        self._revoked: set[bytes] = set()

    def rotate_pin(self) -> str:
        """Local owner only; admitted members remain valid."""
        with self._lock:
            return self._pin.rotate()

    def close(self) -> None:
        """Local owner only; invalidate PIN and all outstanding handles."""
        with self._lock:
            self._pin.close()
            self._members.clear()
            self._revoked.clear()

    def admit_guest(self, source: object, name: object, pin: object,
                    verified_fingerprint: bytes) -> Member | None:
        """After transport key proof, atomically verify PIN and admit a guest.

        No pending PIN success leaves this boundary; a repeated enrolment
        cannot replace or elevate an existing membership. Reserve attempts
        even when the key or membership capacity is invalid.
        """
        with self._lock:
            generation = self._pin.check(source, name, pin)
            if (generation is None or not _valid_key(verified_fingerprint)
                    or len(self._members) + len(self._revoked) >= MAX_MEMBERS
                    or verified_fingerprint in self._members
                    or verified_fingerprint in self._revoked):
                return None
            if not self._pin.is_current(generation):
                return None
            member = Member(verified_fingerprint, Role.GUEST)
            self._members[verified_fingerprint] = member
            return member

    def member_for_verified_key(self, verified_fingerprint: bytes) -> Member | None:
        """Resolve only after transport verifies possession on this connection."""
        if not _valid_key(verified_fingerprint):
            return None
        with self._lock:
            return self._members.get(verified_fingerprint)

    def approve_site(self, member: Member) -> bool:
        """Local owner only; replace handle so old guest sessions stay invalid."""
        with self._lock:
            if not self._current(member) or member.role is not Role.GUEST:
                return False
            self._members[member.fingerprint] = Member(member.fingerprint, Role.SITE)
            return True

    def revoke(self, member: Member) -> bool:
        """Local owner only; block this key until the room closes and reopens."""
        with self._lock:
            if not self._current(member):
                return False
            del self._members[member.fingerprint]
            self._revoked.add(member.fingerprint)
            return True

    def _current(self, member: object) -> bool:
        return (type(member) is Member and _valid_key(member.fingerprint)
                and self._members.get(member.fingerprint) is member)

    def allows(self, member: object, capability: object) -> bool:
        """Check a local session handle at each dispatch, not just on connect.

        Transport must fence queued mutations and cancel revoked sessions;
        this check alone cannot cancel operations that have already started.
        """
        with self._lock:
            return (self._current(member) and isinstance(member, Member)
                    and capability_allowed(member.role, capability))
