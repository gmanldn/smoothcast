"""Strict v1 federation request framing, independent of SSH/TLS implementation.

Use only on a transport with verified device-key possession. One reader owns
channel timeouts. No listener, dispatch, session issuance or authority changes.
On any protocol error the transport must close the channel, not retry parsing.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
import time
from collections.abc import Callable
from typing import Protocol, TypeGuard, cast

VERSION = 1
MAX_FRAME_BYTES = 4096
FRAME_SECONDS = 5.0
_ID = re.compile(r"[0-9a-f]{32}")
_HELLO_FIELDS = {"type", "min", "max"}
_SNAPSHOT_FIELDS = {"type", "v", "room_id", "site_id", "node_id", "operation_id",
                    "authority_epoch", "payload"}


class WireError(ValueError):
    """Invalid or incomplete frame; never includes remote input."""


class Channel(Protocol):
    def recv(self, size: int) -> bytes: ...
    def settimeout(self, value: float) -> None: ...


@dataclass(frozen=True)
class PeerIdentity:
    room_id: str
    site_id: str
    node_id: str


@dataclass(frozen=True)
class SnapshotRequest:
    operation_id: str
    authority_epoch: int


def _id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _integer(value: object, high: int) -> TypeGuard[int]:
    return type(value) is int and 0 <= value <= high


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise WireError("duplicate field")
        out[key] = value
    return out


def _reject_number(_value: str) -> None:
    raise WireError("unsupported number")


def _parse(data: bytes) -> dict[str, object]:
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_constant=_reject_number, parse_float=_reject_number)
    except (ValueError, RecursionError):
        raise WireError("invalid frame") from None
    if not isinstance(value, dict):
        raise WireError("invalid frame")
    return value


def _shape(message: dict[str, object]) -> None:
    kind = message.get("type")
    if kind == "hello":
        low, high = message.get("min"), message.get("max")
        if (set(message) == _HELLO_FIELDS and _integer(low, 65535)
                and _integer(high, 65535) and 1 <= low <= high):
            return
    if kind == "room.snapshot":
        if (set(message) == _SNAPSHOT_FIELDS and _integer(message.get("v"), 65535)
                and message["v"] == VERSION
                and all(_id(message.get(k)) for k in
                        ("room_id", "site_id", "node_id", "operation_id"))
                and _integer(message.get("authority_epoch"), (1 << 63) - 1)
                and type(message["payload"]) is dict and not message["payload"]):
            return
    raise WireError("unsupported message")


def pack_message(message: dict[str, object]) -> bytes:
    """Encode a locally constructed supported request, including length prefix."""
    _shape(message)
    try:
        body = json.dumps(message, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise WireError("invalid frame") from None
    if not 0 < len(body) <= MAX_FRAME_BYTES:
        raise WireError("invalid frame length")
    return len(body).to_bytes(4, "big") + body


def read_message(channel: Channel, *, clock: Callable[[], float] = time.monotonic
                 ) -> dict[str, object]:
    """Read one bounded frame; one absolute deadline covers header and body."""
    start = clock()
    if not math.isfinite(start):
        raise WireError("invalid clock")
    deadline = start + FRAME_SECONDS
    last = start

    def remaining() -> float:
        nonlocal last
        now = clock()
        if not math.isfinite(now) or now < last or now >= deadline:
            raise WireError("frame deadline")
        last = now
        return deadline - now

    def exact(size: int) -> bytes:
        result = bytearray()
        while len(result) < size:
            try:
                channel.settimeout(remaining())
                chunk = channel.recv(size - len(result))
            except OSError:
                raise WireError("incomplete frame") from None
            remaining()
            if not chunk or len(chunk) > size - len(result):
                raise WireError("incomplete frame")
            result.extend(chunk)
        return bytes(result)

    size = int.from_bytes(exact(4), "big")
    if not 0 < size <= MAX_FRAME_BYTES:
        raise WireError("invalid frame length")
    message = _parse(exact(size))
    _shape(message)
    return message


class ServerReader:
    """Negotiate once, then read scoped snapshot requests from a verified peer.

    Identity must come from the trusted transport/membership binding, never
    from hello or request data. Any error permanently fences this reader.
    Snapshot is intentionally the only operation; no mutation or generic RPC.
    """

    def __init__(self, channel: Channel, peer: PeerIdentity,
                 *, clock: Callable[[], float] = time.monotonic) -> None:
        if not all(_id(v) for v in (peer.room_id, peer.site_id, peer.node_id)):
            raise WireError("invalid peer identity")
        self._channel, self._peer, self._clock = channel, peer, clock
        self._negotiated = False
        self._failed = False

    def _read(self) -> dict[str, object]:
        return read_message(self._channel, clock=self._clock)

    def negotiate(self) -> int:
        try:
            if self._failed or self._negotiated:
                raise WireError("invalid protocol state")
            msg = self._read()
            if (msg["type"] != "hello" or not
                    cast(int, msg["min"]) <= VERSION <= cast(int, msg["max"])):
                raise WireError("unsupported version")
            self._negotiated = True
            return VERSION
        except WireError:
            self._failed = True
            raise

    def snapshot(self) -> SnapshotRequest:
        try:
            if self._failed or not self._negotiated:
                raise WireError("invalid protocol state")
            msg = self._read()
            if (msg["type"] != "room.snapshot" or
                    (msg["room_id"], msg["site_id"], msg["node_id"]) !=
                    (self._peer.room_id, self._peer.site_id, self._peer.node_id)):
                raise WireError("invalid request scope")
            return SnapshotRequest(cast(str, msg["operation_id"]),
                                   cast(int, msg["authority_epoch"]))
        except WireError:
            self._failed = True
            raise
