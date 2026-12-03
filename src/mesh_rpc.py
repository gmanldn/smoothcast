"""Tiny typed request/response router over a ``mesh_ports.Transport`` (ticket #397).

Several mesh layers (membership probes, record sync) share one request channel.
``RpcRouter`` owns the transport's request handler and dispatches by *kind*:
payload ``<kind>\\n<json-object>``, reply ``<json-object>``. Both directions
require UTF-8, unique object keys, and finite numbers. An unknown kind,
malformed body or raising handler yields no reply (the caller sees "refused"),
never an exception on the mesh loop. GTK-free.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
import json
import math
import re
import time
from typing import Any

from mesh_ports import Clock, Transport

MAX_RPC_BYTES = 128 * 1024
# Stable transport error: the request was refused before dispatch and may be
# retried after backoff. Timeouts can have an unknown
# remote outcome and are not safe for blind mutation retries.
RETRYABLE_BUSY = "busy"
_KIND = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
# Handler time is how long one request holds the mesh loop (#1230). Keep the last few per
# registered kind (a bounded set) so a slow callback is attributable before anything is tuned.
HANDLER_SAMPLES = 64
SLOW_HANDLER_S = 0.1

Handler = Callable[[str, dict[str, Any]], "dict[str, Any] | None"]
Callback = Callable[["dict[str, Any] | None", "str | None"], None]


def _encode_object(body: dict[str, Any], *, prefix: bytes = b"") -> bytes:
    if not isinstance(body, dict):
        raise ValueError("rpc body must be an object")
    data = prefix + json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(data) > MAX_RPC_BYTES:
        raise ValueError("rpc message is too large")
    return data


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate rpc object key")
    return obj


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("non-finite rpc number")
    return value


def _decode_object(data: bytes) -> dict[str, Any]:
    value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                       parse_float=_finite_float, parse_constant=_finite_float)
    if not isinstance(value, dict):
        raise ValueError("rpc body must be an object")
    return value


def encode_request(kind: str, body: dict[str, Any]) -> bytes:
    if not _KIND.fullmatch(kind):
        raise ValueError("invalid rpc kind")
    return _encode_object(body, prefix=kind.encode("ascii") + b"\n")


RATE_CAPACITY = 200.0
RATE_REFILL_PER_S = 100.0
MAX_BUCKETS = 256


class RpcRouter:
    """Dispatches by kind. *protected* kinds consult ``authorize(source, kind)``;
    with a *clock*, every source is also rate limited by a token bucket."""

    def __init__(self, transport: Transport, *,
                 authorize: Callable[[str, str], bool] | None = None,
                 clock: Clock | None = None) -> None:
        self._transport = transport
        self._handlers: dict[str, Handler] = {}
        self._protected: set[str] = set()
        self._authorize = authorize
        self._clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self.errors = 0
        self.denied = 0
        self.rate_limited = 0
        self.slow_handlers = 0
        self._handler_time: dict[str, deque[float]] = {}
        transport.set_request_handler(self._dispatch)

    def register(self, kind: str, handler: Handler, *, protected: bool = False) -> None:
        if not _KIND.fullmatch(kind):
            raise ValueError("invalid rpc kind")
        self._handlers[kind] = handler
        self._handler_time.setdefault(kind, deque(maxlen=HANDLER_SAMPLES))
        if protected:
            self._protected.add(kind)

    def _now(self) -> float:
        return self._clock.monotonic() if self._clock is not None else time.monotonic()

    def _note_handler(self, kind: str, seconds: float) -> None:
        self._handler_time[kind].append(max(0.0, seconds))
        if seconds >= SLOW_HANDLER_S:
            self.slow_handlers += 1

    def handler_timing(self) -> dict[str, dict[str, float]]:
        """Per kind: recent handler count, p95 and max in milliseconds. Read-only, bounded."""
        out: dict[str, dict[str, float]] = {}
        for kind, samples in self._handler_time.items():
            if not samples:
                continue
            ordered = sorted(samples)
            p95 = ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)]
            out[kind] = {"count": len(ordered), "p95_ms": round(p95 * 1000, 3),
                         "max_ms": round(ordered[-1] * 1000, 3)}
        return out

    def _allow_rate(self, source: str) -> bool:
        if self._clock is None:
            return True
        now = self._clock.monotonic()
        tokens, stamp = self._buckets.pop(source, (RATE_CAPACITY, now))
        tokens = min(RATE_CAPACITY, tokens + (now - stamp) * RATE_REFILL_PER_S)
        allowed = tokens >= 1.0
        self._buckets[source] = (tokens - 1.0 if allowed else tokens, now)
        while len(self._buckets) > MAX_BUCKETS:
            self._buckets.popitem(last=False)
        return allowed

    def call(self, address: str, kind: str, body: dict[str, Any], callback: Callback,
             timeout: float = 3.0) -> None:
        """Send once; callers may retry ``busy`` after backoff.

        A timeout or unreachable result after submission can have an unknown
        remote outcome, so callers must reconcile before retrying mutations.
        """
        try:
            payload = encode_request(kind, body)
        except (ValueError, TypeError, RecursionError):
            callback(None, "invalid")
            return

        def done(reply: bytes | None, error: str | None) -> None:
            if reply is None:
                callback(None, error or "failed")
                return
            try:
                if len(reply) > MAX_RPC_BYTES:
                    raise ValueError("rpc message is too large")
                value = _decode_object(reply)
            except (ValueError, RecursionError):
                callback(None, "protocol")
            else:
                callback(value, None)

        self._transport.request(address, payload, done, timeout)

    def _dispatch(self, source: str, payload: bytes) -> bytes | None:
        try:
            if len(payload) > MAX_RPC_BYTES:
                return None
            head, separator, tail = payload.partition(b"\n")
            if not separator:
                return None
            kind = head.decode("ascii")
            handler = self._handlers.get(kind)
            if handler is None:
                return None
            if not self._allow_rate(source):
                self.rate_limited += 1
                return None
            if (kind in self._protected and self._authorize is not None
                    and not self._authorize(source, kind)):
                self.denied += 1
                return None
            body = _decode_object(tail)
            started = self._now()
            try:
                reply = handler(source, body)
            finally:
                self._note_handler(kind, self._now() - started)
            if reply is None:
                return None
            return _encode_object(reply)
        except Exception:                       # never raise into the transport  # noqa: BLE001 - never raise into the transport; counted
            self.errors += 1
            return None
