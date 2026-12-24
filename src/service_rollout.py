"""Execute one isolated service replacement under its owner's transaction fence.

The adapter, not this executor, owns process identity, durable journal, exclusive
reservation and bounded manager calls. Unwired/in-process services must not supply
an adapter. Buffer-dependent steps remain deferred until the owner can consume a
real media reservation under the same fence. No whole-node restart fallback.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import ContextManager, Protocol

from upgrade_contract import _valid_sha
from upgrade_service_plan import RESTART_SERVICES, ServiceStep, admit_service_step


@dataclass(frozen=True)
class LoadedService:
    service: str
    sha: str
    instance: str  # owner-verified, boot-scoped process birth identity


@dataclass(frozen=True)
class Request:
    previous: LoadedService
    candidate: str
    operation: str  # owner-unique durable transaction identity


@dataclass(frozen=True)
class Observation:
    loaded: LoadedService
    healthy: bool
    continuity: bool


@dataclass(frozen=True)
class Outcome:
    state: str  # deferred, committed, rolled_back, recovery
    reason: str


class Transaction(Protocol):
    """All calls are bounded and fenced by the same service owner.

    Journal transitions must be durable and bound to the entire request.
    Replace verifies the exact previous process before stopping it. Restore
    may affect only a process owned by this operation, or a proven vacant
    service slot; unknown ownership must raise, never kill a guessed process.
    Observe independently verifies actual loaded code, health and continuity.
    """

    def observe(self) -> Observation: ...
    def evidence(self) -> ServiceStep: ...
    def record(self, phase: str) -> bool: ...
    def replace(self) -> None: ...
    def restore(self) -> None: ...


class Owner(Protocol):
    def reserve(self, request: Request) -> ContextManager[Transaction | None]:
        """Exclude concurrent operations; refuse unresolved durable intent/replay."""
        ...


def _identity(value: object) -> bool:
    return (isinstance(value, LoadedService) and isinstance(value.service, str)
            and value.service in RESTART_SERVICES and _valid_sha(value.sha)
            and isinstance(value.instance, str) and 0 < len(value.instance) <= 256)


def _observed(observation: object, service: str, sha: str) -> bool:
    return (isinstance(observation, Observation) and _identity(observation.loaded)
            and observation.loaded.service == service and observation.loaded.sha == sha
            and observation.healthy is True and observation.continuity is True)


def _admission(tx: Transaction, request: Request) -> str:
    step = tx.evidence()
    if not isinstance(step, ServiceStep) or step.service != request.previous.service:
        return "scope_unverified"
    verdict = admit_service_step(step, expected_sha=request.candidate)
    if not verdict.allowed:
        return verdict.code
    if step.requires_buffer:
        return "media_reservation_required"
    seen = tx.observe()
    if (not _observed(seen, request.previous.service, request.previous.sha)
            or seen.loaded != request.previous):
        return "loaded_identity_changed"
    return ""


def _execute(tx: Transaction, request: Request) -> Outcome:
    reason = _admission(tx, request)
    if reason:
        return Outcome("deferred", reason)
    if tx.record("intent") is not True:
        return Outcome("recovery", "intent_unconfirmed")
    # Durable I/O may take time; re-prove the live admission before mutation.
    reason = _admission(tx, request)
    if reason:
        if tx.record("cancelled") is not True:
            return Outcome("recovery", "cancel_unconfirmed")
        return Outcome("deferred", reason)
    try:
        tx.replace()
        seen = tx.observe()
        if (not _observed(seen, request.previous.service, request.candidate)
                or seen.loaded.instance == request.previous.instance):
            raise RuntimeError("candidate identity or continuity unconfirmed")
    except Exception:  # noqa: BLE001 - reconcile only within the owner fence
        tx.restore()
        if not _observed(tx.observe(), request.previous.service, request.previous.sha):
            return Outcome("recovery", "rollback_unconfirmed")
        if tx.record("rolled_back") is not True:
            return Outcome("recovery", "rollback_journal_unconfirmed")
        return Outcome("rolled_back", "replacement_failed")
    # An ambiguous commit write is NOT permission to undo a possibly committed
    # replacement. The durable journal and observed process require reconciliation.
    if tx.record("committed") is not True:
        return Outcome("recovery", "commit_unconfirmed")
    return Outcome("committed", "verified_replacement")


def execute(owner: Owner, request: Request) -> Outcome:
    """Replace only the requested service; never claim success from a plan alone."""
    if (not isinstance(request, Request) or not _identity(request.previous)
            or not _valid_sha(request.candidate) or request.previous.sha == request.candidate
            or not isinstance(request.operation, str) or not 0 < len(request.operation) <= 256):
        return Outcome("deferred", "invalid_request")
    try:
        with owner.reserve(request) as tx:
            if tx is None:
                return Outcome("deferred", "reservation_refused")
            return _execute(tx, request)
    except Exception:  # noqa: BLE001 - uncertain reservation, journal or process state
        return Outcome("recovery", "owner_state_unconfirmed")
