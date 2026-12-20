"""Versioned wire contract for fixed-configuration election messages."""
from __future__ import annotations

from dataclasses import dataclass
import json

from mesh_roles import VoteRequest

SCHEMA = 1
MAX_BYTES = 4096
MAX_DEPTH = 32
MAX_COUNTER = 2**53 - 1


class VoteProtocolError(ValueError):
    """Malformed, incompatible, or misbound election message."""


@dataclass(frozen=True)
class VoteReply:
    room_id: str
    config_epoch: int
    term: int
    candidate: str
    voter: str
    granted: bool

    def wire(self) -> dict:
        return {
            "schema": SCHEMA,
            "kind": "vote_reply",
            "room_id": self.room_id,
            "config_epoch": self.config_epoch,
            "term": self.term,
            "candidate": self.candidate,
            "voter": self.voter,
            "granted": self.granted,
        }


def _identity(value: object, field: str) -> str:
    if (not isinstance(value, str) or len(value) != 32
            or any(char not in "0123456789abcdef" for char in value)):
        raise VoteProtocolError(f"invalid_{field}")
    return value


def _counter(value: object, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= MAX_COUNTER:
        raise VoteProtocolError(f"invalid_{field}")
    return value


def _packed(value: object) -> bytes:
    if type(value) is not dict:
        raise VoteProtocolError("invalid_object")
    # Reject excessive structure before allocating a serialized copy. Count
    # a conservative lower bound on JSON bytes; the final encoding still
    # enforces the exact size (including escaping and separators).
    remaining = MAX_BYTES

    def visit(item: object, depth: int) -> None:
        nonlocal remaining
        if depth > MAX_DEPTH:
            raise VoteProtocolError("message_too_complex")
        remaining -= 1
        if type(item) is str:
            remaining -= len(item) + 1  # closing and opening quotes
        elif type(item) is int:
            # log10(2) > 0.3: a conservative digit lower bound from
            # bit length, without converting attacker-controlled integers.
            remaining -= max(0, item.bit_length() - 1) * 3 // 10 + (item < 0)
        if remaining < 0:
            raise VoteProtocolError("message_too_large")
        if type(item) is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise VoteProtocolError("invalid_json")
                visit(key, depth + 1)
                visit(child, depth + 1)
        elif type(item) is list:
            for child in item:
                visit(child, depth + 1)
        elif item is not None and type(item) not in (str, int, bool, float):
            raise VoteProtocolError("invalid_json")

    visit(value, 0)
    try:
        packed = json.dumps(value, sort_keys=True, separators=(",", ":"),
                            allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise VoteProtocolError("invalid_json") from exc
    if len(packed) > MAX_BYTES:
        raise VoteProtocolError("message_too_large")
    return packed


def _object(value: object) -> dict:
    if type(value) is not dict:
        raise VoteProtocolError("invalid_object")
    _packed(value)
    return value


def _required(value: dict, fields: frozenset[str]) -> None:
    if fields - value.keys():
        raise VoteProtocolError("missing_field")


def parse_vote_request(raw: object, *, authenticated_sender: str) -> VoteRequest:
    value = _object(raw)
    required = frozenset({"schema", "kind", "room_id", "config_epoch", "term",
                          "candidate", "last_log_term", "last_log_index"})
    _required(value, required)
    if value["schema"] != SCHEMA or type(value["schema"]) is not int:
        raise VoteProtocolError("unsupported_schema")
    if value["kind"] != "vote_request":
        raise VoteProtocolError("wrong_kind")
    room = _identity(value["room_id"], "room_id")
    candidate = _identity(value["candidate"], "candidate")
    sender = _identity(authenticated_sender, "authenticated_sender")
    if candidate != sender:
        raise VoteProtocolError("candidate_sender_mismatch")
    request = VoteRequest(
        room,
        _counter(value["config_epoch"], "config_epoch", minimum=1),
        _counter(value["term"], "term", minimum=1),
        candidate,
        _counter(value["last_log_term"], "last_log_term"),
        _counter(value["last_log_index"], "last_log_index"),
    )
    # A log entry's term can never exceed the current term; reject the impossible
    # claim at the wire boundary exactly as vote_request_wire refuses to produce it.
    if request.last_log_term > request.term:
        raise VoteProtocolError("invalid_log_term")
    return request


def vote_request_wire(request: VoteRequest) -> dict:
    _identity(request.room_id, "room_id")
    _identity(request.candidate, "candidate")
    _counter(request.config_epoch, "config_epoch", minimum=1)
    _counter(request.term, "term", minimum=1)
    _counter(request.last_log_term, "last_log_term")
    _counter(request.last_log_index, "last_log_index")
    if request.last_log_term > request.term:
        raise VoteProtocolError("invalid_log_term")
    return {
        "schema": SCHEMA,
        "kind": "vote_request",
        "room_id": request.room_id,
        "config_epoch": request.config_epoch,
        "term": request.term,
        "candidate": request.candidate,
        "last_log_term": request.last_log_term,
        "last_log_index": request.last_log_index,
    }


def parse_vote_reply(raw: object, *, authenticated_sender: str,
                     request: VoteRequest) -> VoteReply:
    value = _object(raw)
    required = frozenset({"schema", "kind", "room_id", "config_epoch", "term",
                          "candidate", "voter", "granted"})
    _required(value, required)
    if value["schema"] != SCHEMA or type(value["schema"]) is not int:
        raise VoteProtocolError("unsupported_schema")
    if value["kind"] != "vote_reply":
        raise VoteProtocolError("wrong_kind")
    room = _identity(value["room_id"], "room_id")
    candidate = _identity(value["candidate"], "candidate")
    voter = _identity(value["voter"], "voter")
    sender = _identity(authenticated_sender, "authenticated_sender")
    if voter != sender:
        raise VoteProtocolError("voter_sender_mismatch")
    epoch = _counter(value["config_epoch"], "config_epoch", minimum=1)
    term = _counter(value["term"], "term", minimum=1)
    if (room, epoch, term, candidate) != (
            request.room_id, request.config_epoch, request.term, request.candidate):
        raise VoteProtocolError("reply_request_mismatch")
    if type(value["granted"]) is not bool:
        raise VoteProtocolError("invalid_granted")
    return VoteReply(room, epoch, term, candidate, voter, value["granted"])


def encode_message(value: dict) -> bytes:
    return _packed(value)
