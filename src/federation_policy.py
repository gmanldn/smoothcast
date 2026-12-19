"""Pure federation policy; no networking, persistence or authentication.

Callers must authenticate and bind the principal to the room before checking
capabilities. These helpers do not themselves enable a WAN listener.
See docs/FEDERATED_ROOMS.md.
"""
from __future__ import annotations

from enum import Enum
import re
import secrets

FEDERATION_PORT = 6666


class Role(str, Enum):
    UNENROLLED = "unenrolled"
    GUEST = "guest"
    SITE = "site"
    LOCAL_OWNER = "local_owner"


class Capability(str, Enum):
    ENROL = "enrol"
    ROOM_READ = "room:read"
    ROOM_CONTROL = "room:control"
    MEDIA_READ = "media:read"
    SITE_ADVERTISE = "site:advertise"
    MEMBERSHIP_ADMIN = "membership:admin"
    WAN_ADMIN = "wan:admin"


_SHARED = frozenset({
    Capability.ROOM_READ, Capability.ROOM_CONTROL, Capability.MEDIA_READ,
})
_ALLOWED = {
    Role.UNENROLLED: frozenset({Capability.ENROL}),
    Role.GUEST: _SHARED,
    Role.SITE: _SHARED | {Capability.SITE_ADVERTISE},
    Role.LOCAL_OWNER: _SHARED | {
        Capability.SITE_ADVERTISE, Capability.MEMBERSHIP_ADMIN,
        Capability.WAN_ADMIN,
    },
}


def capability_allowed(
    role: object, capability: object, *, local_owner_context: bool = False,
) -> bool:
    """Reject unknown roles/operations and any remotely asserted owner role."""
    if not isinstance(role, Role) or not isinstance(capability, Capability):
        return False
    if role is Role.LOCAL_OWNER and local_owner_context is not True:
        return False
    return capability in _ALLOWED[role]


def gateway_start_allowed(
    *, enabled: object = False, persistent_node: object = False,
    owner_consent: object = False, room_identity_valid: object = False,
    gateway_qualified: object = False,
) -> bool:
    """All prerequisites must be explicitly true; malformed config fails closed."""
    return all(value is True for value in (
        enabled, persistent_node, owner_consent, room_identity_valid,
        gateway_qualified,
    ))


def generate_pin() -> str:
    """Uniform eight-digit decimal PIN, retaining leading zeroes."""
    return f"{secrets.randbelow(100_000_000):08d}"


def valid_pin(value: object) -> bool:
    """Accept exactly eight ASCII digits, never Unicode digits or integers."""
    return isinstance(value, str) and re.fullmatch(r"[0-9]{8}", value) is not None
