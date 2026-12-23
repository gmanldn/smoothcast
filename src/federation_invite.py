"""Versioned native room invitations; parsing performs no network I/O.

A valid invitation is not proof of trust. Confirm its owner out of band,
resolve through the shared public-only egress guard and pin the SSH host key
before submitting any credentials. See docs/FEDERATED_ROOMS.md.
"""
from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
import ipaddress
import re
import unicodedata
from urllib.parse import quote, unquote

from federation_policy import FEDERATION_PORT

_PREFIX = "smoothcast://join?"
_FIELDS = ("v", "room_id", "name", "host", "port", "fingerprint")
_MAX_URI = 2048


class InvalidInvitation(ValueError):
    """An invalid invitation, with no raw input in the error message."""


@dataclass(frozen=True, repr=False)
class Invitation:
    room_id: str
    name: str
    host: str
    fingerprint: str


def _validate(invite: Invitation) -> None:
    if not re.fullmatch(r"[0-9a-f]{32}", invite.room_id):
        raise InvalidInvitation("invalid room identity")
    if (not invite.name or len(invite.name) > 128 or not invite.name.strip()
            or any(unicodedata.category(c).startswith("C") for c in invite.name)):
        raise InvalidInvitation("invalid room name")
    host = invite.host
    if not host or len(host) > 253 or not host.isascii() or "%" in host:
        raise InvalidInvitation("invalid host")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if (len(labels) < 2 or not labels[-1][0:1].isalpha()
                or labels[-1].lower() in {"local", "localhost", "internal", "home", "lan"}
                or any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", x)
                       for x in labels)):
            raise InvalidInvitation("invalid host") from None
    else:
        if str(ip) != host or not ip.is_global or ip.is_multicast:
            raise InvalidInvitation("invalid public address")
    value = invite.fingerprint
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", value):
        raise InvalidInvitation("invalid host fingerprint")
    raw = base64.b64decode(value[7:] + "=", validate=True)
    if base64.b64encode(raw).decode("ascii").rstrip("=") != value[7:]:
        raise InvalidInvitation("invalid host fingerprint")


def encode_invitation(invite: Invitation) -> str:
    """Create the canonical URI. PINs are never an invitation field."""
    _validate(invite)
    values = ("1", invite.room_id, invite.name, invite.host,
              str(FEDERATION_PORT), invite.fingerprint)
    uri = _PREFIX + "&".join(f"{key}={quote(value, safe='')}"
                             for key, value in zip(_FIELDS, values))
    if len(uri) > _MAX_URI:
        raise InvalidInvitation("invitation too long")
    return uri


def parse_invitation(uri: object) -> Invitation:
    """Reject ambiguous encodings, duplicate/unknown fields and alternate ports."""
    if (not isinstance(uri, str) or len(uri) > _MAX_URI
            or not uri.startswith(_PREFIX)):
        raise InvalidInvitation("invalid invitation")
    result: dict[str, str] = {}
    for field in uri[len(_PREFIX):].split("&"):
        key, sep, raw = field.partition("=")
        if not sep or key not in _FIELDS or key in result:
            raise InvalidInvitation("invalid invitation fields")
        try:
            value = unquote(raw, errors="strict")
            canonical = quote(value, safe="")
        except UnicodeError:
            raise InvalidInvitation("invalid field encoding") from None
        if canonical != raw:
            raise InvalidInvitation("invalid field encoding")
        result[key] = value
    if set(result) != set(_FIELDS) or result["v"] != "1" or result["port"] != str(FEDERATION_PORT):
        raise InvalidInvitation("unsupported invitation")
    invite = Invitation(result["room_id"], result["name"], result["host"], result["fingerprint"])
    _validate(invite)
    return invite


def resolve_invitation(invite: Invitation, *, resolver: Callable | None = None):
    """Return the shared egress policy's checked target, never connect here.

    The transport MUST dial a returned numeric address, never re-resolve the
    hostname, and verify the pinned host key before enrolment. Supply a bounded
    resolver from the network worker for DNS invitations.
    """
    import egress

    _validate(invite)
    host = f"[{invite.host}]" if ":" in invite.host else invite.host
    return egress.check_url(
        f"ssh://{host}:{FEDERATION_PORT}", schemes=("ssh",),
        ports=frozenset({FEDERATION_PORT}), resolver=resolver,
    )
