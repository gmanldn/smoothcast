"""Mesh 2.0 room-authority wire contract (#1228).

Pure validation only. No runtime advertisement, election, queue store or
receiver dispatch. Existing mesh RPC and authenticated peer admission remain
responsible for transport, identity and authorisation.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from peer_protocol import Agreement

CAPABILITY = "mesh.room.authority.v1"
MAX_BYTES = 8192
MAX_COUNTER = 2**53 - 1  # exactly representable by browser JSON numbers
MAX_DEPTH = 6
MAX_ITEMS = 256
_HEX = re.compile(r"[0-9a-f]{32}")
_TOKEN = re.compile(r"[A-Za-z0-9:_.-]{1,128}")
_PRECOMMIT_PHASES = frozenset({"pending", "admitted"})
_COMMITTED_PHASES = frozenset({"committed", "dispatched", "confirmed", "failed", "uncertain"})
_PHASES = _PRECOMMIT_PHASES | _COMMITTED_PHASES | {"rejected", "superseded"}


class AuthorityError(ValueError):
    """Stable protocol rejection code; never contains private payload data."""


def _token(value: object, field: str, *, identity: bool = False) -> str:
    pattern = _HEX if identity else _TOKEN
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise AuthorityError("invalid_" + field)
    return value


def _counter(value: object, field: str, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= MAX_COUNTER:
        raise AuthorityError("invalid_" + field)
    return value


def _canonical(raw: object) -> str:
    # Bound depth and total values before serialising; reject non-wire Python
    # objects and non-string keys rather than allowing JSON coercion.
    remaining = MAX_ITEMS

    def visit(value: object, depth: int) -> None:
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > MAX_DEPTH:
            raise AuthorityError("message_too_complex")
        if type(value) is dict:
            for key, item in value.items():
                if type(key) is not str or len(key) > 128:
                    raise AuthorityError("invalid_key")
                visit(item, depth + 1)
        elif type(value) is list:
            for item in value:
                visit(item, depth + 1)
        elif type(value) is str:
            if len(value) > MAX_BYTES:
                raise AuthorityError("message_too_large")
        elif type(value) is int:
            if abs(value) > MAX_COUNTER:
                raise AuthorityError("invalid_number")
        elif value is not None and type(value) not in (bool, float):
            raise AuthorityError("invalid_json")

    if type(raw) is not dict:
        raise AuthorityError("invalid_object")
    visit(raw, 0)
    try:
        encoded = json.dumps(raw, ensure_ascii=True, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise AuthorityError("invalid_json") from None
    if len(encoded) > MAX_BYTES:
        raise AuthorityError("message_too_large")
    return encoded


@dataclass(frozen=True)
class Command:
    room_id: str
    sender_id: str
    command_id: str
    term: int
    config_epoch: int
    expected_revision: int
    target_id: str
    session_id: str
    generation: int
    action: str
    canonical: str

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.canonical.encode("ascii")).hexdigest()

    def wire(self) -> dict:
        return json.loads(self.canonical)


def parse_command(raw: object) -> Command:
    """Validate an additive envelope; retain unknown fields in its identity.

    Action-specific payload authorisation/validation remains the dispatcher
    responsibility. An unknown extension cannot alter a replay unnoticed.
    """
    canonical = _canonical(raw)
    if _counter(raw.get("v"), "version", 1) != 1:
        raise AuthorityError("unsupported_version")
    if type(raw.get("payload")) is not dict:
        raise AuthorityError("invalid_payload")
    return Command(
        _token(raw.get("room_id"), "room_id", identity=True),
        _token(raw.get("sender_id"), "sender_id", identity=True),
        _token(raw.get("command_id"), "command_id"),
        _counter(raw.get("term"), "term", 1),
        _counter(raw.get("config_epoch"), "config_epoch", 1),
        _counter(raw.get("expected_revision"), "revision"),
        _token(raw.get("target_id"), "target_id"),
        _token(raw.get("session_id"), "session_id", identity=True),
        _counter(raw.get("generation"), "generation"),
        _token(raw.get("action"), "action"),
        canonical,
    )


@dataclass(frozen=True)
class Fence:
    room_id: str
    term: int
    config_epoch: int
    revision: int
    target_id: str
    session_id: str
    generation: int


def check_admission(command: Command, fence: Fence, *,
                    agreement: Agreement | None, authenticated_sender: str,
                    prior_fingerprint: str | None = None) -> str:
    """Return 'new' or 'replay'; caller owns the durable receipt lookup.

    Lookup is scoped to (room, authenticated sender, command ID). A matching
    replay returns the stored receipt only, even after a newer term/revision.
    Never dispatch a replay. This check alone does not prove quorum or grant
    permission; the authoritative writer must check both before committing.
    """
    if (agreement is None or agreement.legacy
            or not agreement.supports(CAPABILITY)):
        raise AuthorityError("capability_required")
    if command.room_id != fence.room_id:
        raise AuthorityError("wrong_room")
    if command.sender_id != authenticated_sender:
        raise AuthorityError("wrong_sender")
    if prior_fingerprint is not None:
        if command.fingerprint != prior_fingerprint:
            raise AuthorityError("altered_replay")
        return "replay"
    if (command.term, command.config_epoch) != (fence.term, fence.config_epoch):
        raise AuthorityError("stale_authority")
    if command.expected_revision != fence.revision:
        raise AuthorityError("stale_revision")
    if (command.target_id, command.session_id, command.generation) != (
            fence.target_id, fence.session_id, fence.generation):
        raise AuthorityError("stale_target")
    return "new"


@dataclass(frozen=True)
class Receipt:
    command_id: str
    term: int
    config_epoch: int
    phase: str
    commit_index: int | None
    reason: str
    canonical: str

    def wire(self) -> dict:
        return json.loads(self.canonical)


def parse_receipt(raw: object) -> Receipt:
    """Validate one receipt and preserve its additive wire fields."""
    canonical = _canonical(raw)
    if _counter(raw.get("v"), "version", 1) != 1:
        raise AuthorityError("unsupported_version")
    phase = raw.get("phase")
    if not isinstance(phase, str) or phase not in _PHASES:
        raise AuthorityError("invalid_phase")
    if "commit_index" not in raw:
        raise AuthorityError("missing_commit_index")
    index = raw["commit_index"]
    if index is not None:
        index = _counter(index, "commit_index", 1)
    if phase in _COMMITTED_PHASES and index is None:
        raise AuthorityError("commit_required")
    if phase in _PRECOMMIT_PHASES and index is not None:
        raise AuthorityError(f"{phase}_not_committed")
    return Receipt(
        _token(raw.get("command_id"), "command_id"),
        _counter(raw.get("term"), "term", 1),
        _counter(raw.get("config_epoch"), "config_epoch", 1),
        phase, index, _token(raw.get("reason"), "reason"), canonical,
    )
