"""Bounded, privacy-safe command timing across portal, GTK and receiver workers.

Trace identifiers are opaque. Untrusted client IDs are HMACed, never exported;
media titles, file paths, device names, payloads and exception strings are not
stored. The ring is deliberately memory-only and does not start background IO.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from functools import wraps
import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Callable, Iterator

MAX_TRACES = 96
MAX_STAGES = 24
MAX_EXPORT = 32
_ID_KEY = secrets.token_bytes(32)
_ALLOWED_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")
_STAGE_NAMES = frozenset({
    "received", "fenced", "dispatched", "worker_queued", "receiver_call",
    "receiver_ack", "receiver_failed", "receiver_confirmed", "unconfirmed",
    "unobserved", "rejected", "completed", "replayed", "status_observed",
    "preflight_started", "subtitle_scanned", "media_probed", "encoder_ready",
    "upload_cast_lane", "upload_queue_requested", "upload_lane_busy",
    "early_cast_declined",
})
_LOCK = threading.RLock()
_RECORDS: OrderedDict[str, Trace] = OrderedDict()
# Receiver status reads run on a discovery worker after the command scope has
# ended. Keep only a bounded, keyed receiver fingerprint -> trace expectation
# so later polling can complete the trace without retaining device IDs.
_RECEIVER_EXPECTATIONS: OrderedDict[str, Trace] = OrderedDict()
# Bounded keyed mutation timestamps let asynchronous status polling discard a
# read that began before a newer command to the same receiver.
_RECEIVER_MUTATIONS: OrderedDict[str, float] = OrderedDict()
_ACTIVE: ContextVar[Trace | None] = ContextVar("smoothcast_command_trace", default=None)


def _label(value: str) -> str:
    return value if isinstance(value, str) and _ALLOWED_NAME.fullmatch(value) else "other"


@dataclass
class Trace:
    id: str
    source: str
    action: str
    started: float = field(default_factory=time.monotonic)
    started_epoch: int = field(default_factory=lambda: int(time.time()), init=False)
    stages: list[dict] = field(default_factory=list)
    # Only keyed fingerprints, state and monotonic ACK time; no raw device ID.
    _expected: tuple[str, str, float] | None = field(default=None, repr=False)
    _unconfirmed: bool = field(default=False, repr=False)

    def mark(self, name: str, *, code: int | None = None) -> None:
        if name not in _STAGE_NAMES:
            return
        try:
            elapsed = max(0, min(3_600_000, round((time.monotonic() - self.started) * 1000)))
            event: dict = {"stage": name, "elapsed_ms": elapsed}
            if type(code) is int and 0 <= code <= 999:
                event["code"] = code
            with _LOCK:
                self.stages.append(event)
                if len(self.stages) > MAX_STAGES:
                    del self.stages[:len(self.stages) - MAX_STAGES]
        except Exception:  # noqa: BLE001 - recording must never fail the command it observes (#4455)
            return


def current_id() -> str | None:
    record = _ACTIVE.get()
    return record.id if record is not None else None


def stage(name: str, *, code: int | None = None) -> None:
    record = _ACTIVE.get()
    if record is not None:
        record.mark(name, code=code)


def clear_receiver_expectation(target: str | None = None) -> None:
    """A newer receiver mutation invalidates an earlier unverified outcome."""
    record = _ACTIVE.get()
    fingerprint = None
    if isinstance(target, str) and target:
        fingerprint = hmac.new(_ID_KEY, target.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    with _LOCK:
        if fingerprint is not None:
            _RECEIVER_EXPECTATIONS.pop(fingerprint, None)
        else:
            # Backends without a target-aware call site must invalidate all
            # pending confirmations rather than risk crediting stale status.
            _RECEIVER_EXPECTATIONS.clear()
        if record is not None:
            record._expected = None
            record._unconfirmed = False
            for key, owner in list(_RECEIVER_EXPECTATIONS.items()):
                if owner is record:
                    _RECEIVER_EXPECTATIONS.pop(key, None)


def _receiver_fingerprint(target: str) -> str:
    return hmac.new(_ID_KEY, target.encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def begin_receiver_mutation(target: str) -> None:
    """Mark the start of a receiver mutation without retaining its identifier."""
    if not isinstance(target, str) or not target:
        return
    fingerprint = _receiver_fingerprint(target)
    with _LOCK:
        _RECEIVER_MUTATIONS[fingerprint] = time.monotonic()
        _RECEIVER_MUTATIONS.move_to_end(fingerprint)
        while len(_RECEIVER_MUTATIONS) > MAX_TRACES:
            _RECEIVER_MUTATIONS.popitem(last=False)


def receiver_mutation_after(target: str, started_at: float) -> bool:
    """Return whether a recent command started after a status read began."""
    if not isinstance(target, str) or not target:
        return False
    fingerprint = _receiver_fingerprint(target)
    with _LOCK:
        mutation_at = _RECEIVER_MUTATIONS.get(fingerprint)
    now = time.monotonic()
    return mutation_at is not None and started_at < mutation_at <= now and now - mutation_at <= 20


def expect_receiver(target: str, state: str) -> None:
    """Remember an ACKed transport outcome, never the receiver name/IP itself."""
    record = _ACTIVE.get()
    if record is None or not isinstance(target, str) or not target:
        return
    if state not in {"PLAYING", "PAUSED", "IDLE"}:
        return
    fingerprint = hmac.new(_ID_KEY, target.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    with _LOCK:
        record._expected = (fingerprint, state, time.monotonic())
        record._unconfirmed = False
        _RECEIVER_EXPECTATIONS[fingerprint] = record
        _RECEIVER_EXPECTATIONS.move_to_end(fingerprint)
        while len(_RECEIVER_EXPECTATIONS) > MAX_TRACES:
            _RECEIVER_EXPECTATIONS.popitem(last=False)


def observe_receiver(target: str, state: str) -> None:
    """Confirm only a fresh state read from the exact receiver that ACKed.

    An ACK alone, a different receiver, an unrecognised state or a stale
    observation never proves that playback changed. No extra device IO occurs.
    """
    if not isinstance(target, str) or not target:
        return
    fingerprint = hmac.new(_ID_KEY, target.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    with _LOCK:
        active = _ACTIVE.get()
        record = (active if active is not None and active._expected is not None
                  and active._expected[0] == fingerprint
                  else _RECEIVER_EXPECTATIONS.get(fingerprint))
        if record is None:
            return
        expected = record._expected
        if expected is None or expected[0] != fingerprint:
            return
        if time.monotonic() - expected[2] > 20:
            record._expected = None
            _RECEIVER_EXPECTATIONS.pop(fingerprint, None)
            # Status is read passively, so a first read after the window only
            # shows the poll was late. Only an explicit contradiction is a
            # negative result; anything else was simply not observed in time.
            if (state not in {expected[1], "BUFFERING", "UNKNOWN", "OFFLINE"}
                    and not record._unconfirmed):
                record.mark("unconfirmed")
            elif not record._unconfirmed:
                record.mark("unobserved")
        elif state == expected[1]:
            record._expected = None
            _RECEIVER_EXPECTATIONS.pop(fingerprint, None)
            record.mark("receiver_confirmed")
        elif state not in {"BUFFERING", "UNKNOWN", "OFFLINE"} and not record._unconfirmed:
            record._unconfirmed = True
            record.mark("unconfirmed")


def _open(source: str, action: str, command_id: str | None, client_id: str | None) -> Trace:
    """Find or create the ring entry; a retried command keeps its first identity."""
    if command_id is not None and client_id is not None:
        digest = hmac.new(_ID_KEY, (client_id + "\0" + command_id).encode("utf-8"),
                          hashlib.sha256).hexdigest()[:24]
    else:
        digest = secrets.token_hex(12)
    with _LOCK:
        record = _RECORDS.get(digest)
        if record is None:
            record = Trace(digest, _label(source), _label(action))
            _RECORDS[digest] = record
        else:
            _RECORDS.move_to_end(digest)
        while len(_RECORDS) > MAX_TRACES:
            _RECORDS.popitem(last=False)
    return record


@contextmanager
def scope(source: str, action: str, *, command_id: str | None = None,
          client_id: str | None = None) -> Iterator[Trace]:
    """Keep a single identity for duplicate commands and nested operations."""
    active = _ACTIVE.get()
    if active is not None:
        yield active
        return
    try:
        record = _open(source, action, command_id, client_id)
    except Exception:  # noqa: BLE001 - an unrecordable command still runs, untraced (#4455)
        record = Trace(secrets.token_hex(12), "other", "other")
    token = _ACTIVE.set(record)
    record.mark("replayed" if record.stages else "received")
    try:
        yield record
    except Exception as exc:  # noqa: BLE001 - record the failure on the trace, then re-raise
        status = getattr(exc, "status", None)
        record.mark("rejected", code=status if type(status) is int else None)
        raise
    finally:
        record.mark("completed")
        _ACTIVE.reset(token)


def propagate(callback: Callable | None) -> Callable | None:
    """Explicitly preserve the current trace through a worker/GLib handoff."""
    if callback is None or _ACTIVE.get() is None:
        return callback
    context = copy_context()

    @wraps(callback)
    def wrapped(*args, **kwargs):
        return context.copy().run(callback, *args, **kwargs)

    return wrapped


# Failures first; a late matching status read supersedes an earlier mismatch.
_OUTCOMES = (("rejected", "rejected"), ("receiver_failed", "failed"),
             ("receiver_confirmed", "confirmed"), ("unconfirmed", "unconfirmed"),
             ("unobserved", "unobserved"), ("completed", "completed"))


def _outcome(stages: list[dict]) -> str:
    """Classify the latest attempt only; a retry must not inherit an older result."""
    names: list[str] = []
    for event in stages:
        if event["stage"] in ("received", "replayed"):
            names = []
        else:
            names.append(event["stage"])
    return next((label for stage_name, label in _OUTCOMES if stage_name in names), "pending")


def recent(limit: int = MAX_EXPORT) -> list[dict]:
    """Return detached, bounded, data-minimised traces for support bundles.

    Each row says who (allowlisted source label, never a client or device
    identity), what (allowlisted action label), when and with what outcome.
    """
    bounded = min(MAX_EXPORT, max(0, limit)) if type(limit) is int else 0
    with _LOCK:
        return [{"id": rec.id, "started_at": rec.started_epoch,
                 "source": rec.source, "action": rec.action,
                 "outcome": _outcome(rec.stages),
                 "stages": [dict(e) for e in rec.stages]}
                for rec in list(_RECORDS.values())[-bounded:]] if bounded else []


def developer_snapshot(limit: int = 16) -> list[dict]:
    """Detached traces with bounded labels and phases, never command payloads."""
    bounded = min(MAX_TRACES, max(0, limit)) if type(limit) is int else 0
    with _LOCK:
        return [{"id": rec.id, "started_at": rec.started_epoch,
                 "source": rec.source, "action": rec.action,
                 "stages": [dict(event) for event in rec.stages]}
                for rec in list(_RECORDS.values())[-bounded:]] if bounded else []

def traced(source: str, action: str):
    """Decorate a desktop handler without disturbing an existing portal trace."""
    def decorator(callback: Callable) -> Callable:
        @wraps(callback)
        def wrapped(*args, **kwargs):
            with scope(source, action):
                return callback(*args, **kwargs)
        return wrapped
    return decorator
