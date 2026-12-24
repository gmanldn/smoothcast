"""Pure PREPARE/READY handoff state machine bound to media delivery (#8233).

Evidence is collected via ``collect_evidence``; not activation authority. Every transition takes
caller-supplied evidence and a monotonic ``now``; uncertain or mismatched proof
aborts. Abort/rollback are idempotent and only report ``rollback_required``;
this module never asks anything to STOP or LOAD an active session.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Optional

IDLE, PREPARING, READY, COMMITTED, ABORTED = (
    "idle", "preparing", "ready", "committed", "aborted")
DISRUPTIVE = frozenset({"seek", "load", "source_change", "rate_change"})


@dataclass(frozen=True)
class Evidence:
    process_id: int
    source_lease: str
    candidate: str
    worker: str
    epoch: int
    receiver_owner: str
    endpoint: str          # endpoint actually serving the media
    contiguous_buffer_s: float  # contiguous media timeline seconds measured at receipt
    expires_at: float      # monotonic deadline of this proof
    sources_live: int = 1       # live media sources (peers/origin) still serving
    sources_required: int = 1   # quorum needed to keep redundancy
    uploads_in_progress: int = 0  # in-progress uploads/peer-sourced transfers
    receipt_at: float | None = None
    receipt_deadline: float | None = None
    max_playback_rate: float | None = None  # independently verified upper bound throughout handoff


@dataclass(frozen=True)
class Handoff:
    state: str = IDLE
    bound: Optional[Evidence] = None
    min_buffer_s: float = 0.0
    reason: str = ""
    rollback_required: bool = False
    observed_at: float = 0.0


def _finite(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _invalid_evidence(ev: Evidence, now: float, need: float) -> str:
    if (not _finite(now) or now < 0 or not _finite(ev.expires_at)
            or not _finite(need) or need <= 0):
        return "clock_or_budget_uncertain"
    if not _finite(ev.contiguous_buffer_s) or ev.contiguous_buffer_s < 0:
        return "buffer_uncertain"
    if (type(ev.process_id) is not int or ev.process_id <= 0
            or type(ev.epoch) is not int or ev.epoch < 0
            or any(not isinstance(value, str) or not value.strip() for value in
                   (ev.source_lease, ev.candidate, ev.worker, ev.receiver_owner, ev.endpoint))):
        return "identity_uncertain"
    if (type(ev.sources_live) is not int or ev.sources_live < 0
            or type(ev.sources_required) is not int or ev.sources_required < 1
            or type(ev.uploads_in_progress) is not int or ev.uploads_in_progress < 0):
        return "source_state_uncertain"
    if ev.receipt_at is not None or ev.receipt_deadline is not None or ev.max_playback_rate is not None:
        if (not _finite(ev.receipt_at) or not _finite(ev.receipt_deadline)
                or not 0 <= ev.receipt_at <= now < ev.receipt_deadline):
            return "receipt_stale_or_uncertain"
        if not _finite(ev.max_playback_rate) or ev.max_playback_rate < 1:
            return "playback_rate_uncertain"
    return ""


def _mismatch(bound: Evidence, ev: Evidence, now: float, need: float,
              observed_at: float) -> str:
    bad = _invalid_evidence(ev, now, need)
    if bad:
        return bad
    # Validate the recorded proof at its own observation, not at the new
    # receipt's time: a fresh receipt may renew expired receipt freshness.
    if (_invalid_evidence(bound, observed_at, need)
            or observed_at >= bound.expires_at):
        return "bound_evidence_uncertain"
    if now < observed_at:
        return "clock_regressed"
    if bound.receipt_at is not None:
        if ev.receipt_at is None:
            return "receipt_missing"
        if ev.receipt_at < bound.receipt_at:
            return "receipt_regressed"
        if ev.max_playback_rate != bound.max_playback_rate:
            return "playback_rate_bound_changed"
        if ev.receipt_at == bound.receipt_at:
            if ev.receipt_deadline > bound.receipt_deadline:
                return "receipt_deadline_extended"
            if ev.contiguous_buffer_s > bound.contiguous_buffer_s:
                return "receipt_buffer_increased"
    if ev.uploads_in_progress:
        return "upload_in_progress"
    if ev.sources_live < max(ev.sources_required, bound.sources_required):
        return "source_quorum_lost"
    if ev.sources_required != bound.sources_required:
        return "source_quorum_changed"
    for name in ("process_id", "source_lease", "candidate", "worker", "epoch",
                 "receiver_owner", "endpoint"):
        if getattr(bound, name) != getattr(ev, name):
            return f"{name}_changed"
    if now >= ev.expires_at or now >= bound.expires_at:
        return "evidence_expired"
    # Receipt freshness and usable wall-time buffer are different constraints.
    # Count consumption since observation even if no newer receipt arrived.
    remaining = ev.contiguous_buffer_s
    if ev.receipt_at is not None:
        remaining = remaining / ev.max_playback_rate - (now - ev.receipt_at)
    if remaining < need:
        return "buffer_short"
    return ""


def contiguous_buffer_s(ranges: object, position: object) -> float:
    """Real contiguous playable seconds ahead of ``position`` from buffered ranges.

    ``ranges`` is a sequence of ``(start, end)`` receiver-reported intervals. Only
    the chain of touching/overlapping intervals that contains ``position`` counts;
    a gap, a position outside every range, or any malformed input yields 0.0
    (fail closed), never duration minus position.
    """
    if not _finite(position) or position < 0 or not isinstance(ranges, (list, tuple)):
        return 0.0
    spans = []
    for r in ranges:
        if (not isinstance(r, (list, tuple)) or len(r) != 2
                or not _finite(r[0]) or not _finite(r[1]) or r[0] < 0 or r[1] < r[0]):
            return 0.0
        spans.append((r[0], r[1]))
    end = None
    for lo, hi in sorted(spans):
        if end is None:
            if lo <= position < hi:
                end = hi
        elif lo <= end:
            end = max(end, hi)
        else:
            break
    return 0.0 if end is None else end - position


def receipt_fresh(received_at: object, now: object, max_age_s: float = 5.0) -> bool:
    """A receiver receipt is usable only if recent and not from the future."""
    return (_finite(received_at) and _finite(now) and _finite(max_age_s)
            and 0 <= now - received_at <= max_age_s)


def collect_evidence(receipt: object, now: float, *, process_id: int, source_lease: str,
                     candidate: str, worker: str, epoch: int, endpoint: str,
                     expires_at: float, sources_live: int = 1, sources_required: int = 1,
                     uploads_in_progress: int = 0, max_age_s: float = 5.0,
                     max_playback_rate: float | None = None) -> Optional[Evidence]:
    """Build Evidence from a receiver receipt dict, or None (fail closed) if unusable.

    ``receipt`` needs ``owner``, ``position``, ``ranges`` and ``received_at``. A stale,
    future-dated or malformed receipt yields None so the caller cannot commit. The
    buffer is the real contiguous range chain, never duration minus position.
    The caller must prove a sustained upper bound on playback consumption (at
    least 1x even when paused); an instantaneous rate is not such a guarantee.
    """
    if (not isinstance(receipt, dict) or not _finite(max_playback_rate)
            or max_playback_rate < 1):
        return None
    received_at = receipt.get("received_at")
    if (not receipt_fresh(received_at, now, max_age_s)
            or received_at < 0 or max_age_s <= 0):
        return None
    deadline = received_at + max_age_s
    if not _finite(deadline) or now >= deadline:
        return None
    ahead = contiguous_buffer_s(receipt.get("ranges"), receipt.get("position"))
    return Evidence(process_id, source_lease, candidate, worker, epoch,
                    receipt.get("owner"), endpoint, ahead, expires_at,
                    sources_live, sources_required, uploads_in_progress,
                    received_at, deadline, max_playback_rate)


def _abort(h: Handoff, reason: str) -> Handoff:
    if h.state in (COMMITTED, ABORTED):
        return h  # idempotent; a committed handoff is never rolled back here
    return replace(h, state=ABORTED, reason=reason, rollback_required=h.state != IDLE)


def prepare(h: Handoff, ev: Evidence | None, now: float, min_buffer_s: float) -> Handoff:
    """IDLE -> PREPARING, binding the process/lease/candidate/worker/epoch/receiver."""
    if h.state != IDLE:
        return h
    if (not isinstance(ev, Evidence) or _invalid_evidence(ev, now, min_buffer_s)
            or now >= ev.expires_at):
        return replace(h, state=ABORTED, reason="invalid_prepare")
    return Handoff(PREPARING, ev, min_buffer_s, observed_at=now)


def ready(h: Handoff, ev: Evidence | None, now: float) -> Handoff:
    """PREPARING -> READY only when fresh evidence still matches and buffer suffices."""
    if h.state not in (PREPARING, READY):
        return h
    if not isinstance(ev, Evidence):
        return _abort(h, "evidence_missing")
    if not isinstance(h.bound, Evidence):
        return _abort(h, "bound_evidence_missing")
    bad = _mismatch(h.bound, ev, now, h.min_buffer_s, h.observed_at)
    if bad:
        return _abort(h, bad)
    if (h.state == READY and now == h.observed_at
            and ev.expires_at >= h.bound.expires_at
            and replace(ev, expires_at=h.bound.expires_at) == h.bound):
        return h
    # Refresh evidence without extending the original authority deadline.
    bound = replace(ev, expires_at=min(h.bound.expires_at, ev.expires_at))
    return replace(h, state=READY, bound=bound, observed_at=now)


def commit(h: Handoff, ev: Evidence | None, now: float) -> Handoff:
    """READY -> COMMITTED after re-proving delivery; any doubt aborts."""
    if h.state == COMMITTED:
        return h
    if h.state != READY:
        return _abort(h, "not_ready")
    if not isinstance(ev, Evidence):
        return _abort(h, "evidence_missing")
    if not isinstance(h.bound, Evidence):
        return _abort(h, "bound_evidence_missing")
    bad = _mismatch(h.bound, ev, now, h.min_buffer_s, h.observed_at)
    if bad:
        return _abort(h, bad)
    bound = replace(ev, expires_at=min(h.bound.expires_at, ev.expires_at))
    return replace(h, state=COMMITTED, bound=bound, observed_at=now)


def interrupt(h: Handoff, event: object) -> Handoff:
    """Abort on seek/LOAD/source change; unknown events abort as uncertain."""
    return _abort(h, event if type(event) is str and event in DISRUPTIVE else "uncertain_event")


def rollback(h: Handoff) -> Handoff:
    """Acknowledge rollback done (idempotent); pure bookkeeping, no playback effect."""
    if h.state != ABORTED or not h.rollback_required:
        return h
    return replace(h, rollback_required=False)
