"""Pure PREPARE/READY handoff state machine bound to media delivery (#8233).

Not wired into the updater and not activation authority. Every transition takes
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
DISRUPTIVE = frozenset({"seek", "load", "source_change"})


@dataclass(frozen=True)
class Evidence:
    process_id: int
    source_lease: str
    candidate: str
    worker: str
    epoch: int
    receiver_owner: str
    endpoint: str          # endpoint actually serving the media
    contiguous_buffer_s: float  # real contiguous playable seconds, not duration-position
    expires_at: float      # monotonic deadline of this proof
    sources_live: int = 1       # live media sources (peers/origin) still serving
    sources_required: int = 1   # quorum needed to keep redundancy
    uploads_in_progress: int = 0  # in-progress uploads/peer-sourced transfers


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
    return ""


def _mismatch(bound: Evidence, ev: Evidence, now: float, need: float,
              observed_at: float) -> str:
    bad = _invalid_evidence(ev, now, need)
    if bad:
        return bad
    if now < observed_at:
        return "clock_regressed"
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
    if ev.contiguous_buffer_s < need:
        return "buffer_short"
    return ""


def _abort(h: Handoff, reason: str) -> Handoff:
    if h.state in (COMMITTED, ABORTED):
        return h  # idempotent; a committed handoff is never rolled back here
    return replace(h, state=ABORTED, reason=reason, rollback_required=h.state != IDLE)


def prepare(h: Handoff, ev: Evidence, now: float, min_buffer_s: float) -> Handoff:
    """IDLE -> PREPARING, binding the process/lease/candidate/worker/epoch/receiver."""
    if h.state != IDLE:
        return h
    if _invalid_evidence(ev, now, min_buffer_s) or now >= ev.expires_at:
        return replace(h, state=ABORTED, reason="invalid_prepare")
    return Handoff(PREPARING, ev, min_buffer_s, observed_at=now)


def ready(h: Handoff, ev: Evidence, now: float) -> Handoff:
    """PREPARING -> READY only when fresh evidence still matches and buffer suffices."""
    if h.state not in (PREPARING, READY):
        return h
    bad = _mismatch(h.bound, ev, now, h.min_buffer_s, h.observed_at)
    if bad:
        return _abort(h, bad)
    if h.state == READY and now == h.observed_at and ev.expires_at >= h.bound.expires_at:
        return h
    # Refresh evidence without extending the original authority deadline.
    bound = replace(ev, expires_at=min(h.bound.expires_at, ev.expires_at))
    return replace(h, state=READY, bound=bound, observed_at=now)


def commit(h: Handoff, ev: Evidence, now: float) -> Handoff:
    """READY -> COMMITTED after re-proving delivery; any doubt aborts."""
    if h.state == COMMITTED:
        return h
    if h.state != READY:
        return _abort(h, "not_ready")
    bad = _mismatch(h.bound, ev, now, h.min_buffer_s, h.observed_at)
    return _abort(h, bad) if bad else replace(h, state=COMMITTED, bound=ev, observed_at=now)


def interrupt(h: Handoff, event: str) -> Handoff:
    """Abort on seek/LOAD/source change; unknown events abort as uncertain."""
    return _abort(h, event if event in DISRUPTIVE else "uncertain_event")


def rollback(h: Handoff) -> Handoff:
    """Acknowledge rollback done (idempotent); pure bookkeeping, no playback effect."""
    if h.state != ABORTED or not h.rollback_required:
        return h
    return replace(h, rollback_required=False)
