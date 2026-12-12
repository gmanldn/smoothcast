"""Recovery admission, exact-SHA test promotion and MAJOR candidate refs.

Pure decisions with injected ref and decision-store IO, so every behaviour is
testable with fake refs. Nothing here touches git, GitHub or ``main``.

* ``admit_recovery`` authorises exactly one explicit recovery attempt after a
  latch: a code/test fix pins a later develop snapshot; a confirmed
  infrastructure fault retries the same SHA once. ``fail_recovery`` keeps the
  same blocker ticket and returns to the hold.
* ``promote`` records the previous test tip and candidate decision before any
  ref moves (so a replay reuses the same decision), fast-forwards ``test`` to
  the qualified SHA with read-back, and for a SemVer MAJOR transition also
  requires successful builds and creates ``Candidate_x.x.x`` create-only.
* ``reopen`` says what to do once promotion is confirmed: resolve the blocker,
  release the reservation and admit the latest changed develop SHA.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Callable, Optional, Protocol

Ancestor = Callable[[str, str], bool]
TEST = "test"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)\Z")


class CandidateConflict(Exception):
    """A candidate ref exists at a different commit; recovery is required."""


class RecoveryRefused(Exception):
    """The requested recovery or reopening is not authorised or not safe."""


class Refs(Protocol):
    def get(self, name: str) -> Optional[str]: ...
    def fast_forward(self, name: str, sha: str) -> None: ...
    def create(self, name: str, sha: str) -> bool: ...  # False when it already exists


class Store(Protocol):
    def get(self, sha: str) -> Optional["Decision"]: ...
    def put(self, decision: "Decision") -> None: ...


def _parts(version: str) -> tuple[int, int, int]:
    found = _VERSION.match(version.strip())
    if not found:
        raise ValueError(f"not a MAJOR.MINOR.PATCH version: {version!r}")
    return tuple(int(x) for x in found.groups())  # type: ignore[return-value]


# ------------------------------------------------------------- promotion

@dataclass(frozen=True)
class Decision:
    sha: str
    version: str
    previous_tip: str
    previous_version: str
    candidate: Optional[str]


def decide(sha: str, version: str, previous_tip: str, previous_version: str) -> Decision:
    """Candidate only for a MAJOR increase relative to the previous test tip."""
    new, old = _parts(version), _parts(previous_version)
    candidate = "Candidate_{}.{}.{}".format(*new) if new[0] > old[0] else None
    return Decision(sha, version.lstrip("v"), previous_tip, previous_version.lstrip("v"), candidate)


def ensure_candidate(refs: Refs, name: str, sha: str) -> str:
    """Create-only. Returns "created" or "exists"; a different commit conflicts."""
    if refs.create(name, sha):
        return "created"
    if refs.get(name) == sha:
        return "exists"
    raise CandidateConflict(f"{name} already names a different commit")


@dataclass(frozen=True)
class Outcome:
    confirmed: bool
    decision: Optional[Decision]
    reason: str = ""
    candidate: Optional[str] = None
    needs_recovery: bool = False


def builds_ok(builds: dict[str, str]) -> bool:
    return bool(builds) and all(result == "success" for result in builds.values())


def promote(decision: Decision, builds: dict[str, str], refs: Refs, store: Store,
            is_ancestor: Optional[Ancestor] = None) -> Outcome:
    """Promote the exact qualified SHA. Idempotent on replay."""
    # A recorded decision wins: after test moved, "previous tip" is the SHA itself.
    recorded = store.get(decision.sha)
    effective = recorded or decision
    if effective.candidate and not builds_ok(builds):
        return Outcome(False, effective, "MAJOR transition needs every required build to succeed")
    tip = refs.get(TEST)
    if tip is None:
        return Outcome(False, effective, "test does not exist")
    if tip != effective.sha and is_ancestor and not is_ancestor(tip, effective.sha):
        return Outcome(False, effective, "test is not an ancestor of the qualified SHA")
    if recorded is None:
        store.put(effective)  # before any ref moves
    if tip != effective.sha:
        refs.fast_forward(TEST, effective.sha)
        if refs.get(TEST) != effective.sha:
            return Outcome(False, effective, "test does not name the qualified SHA after the update")
    if effective.candidate:
        try:
            ensure_candidate(refs, effective.candidate, effective.sha)
        except CandidateConflict as exc:
            return Outcome(False, effective, str(exc), needs_recovery=True)
    return Outcome(True, effective, "promoted", candidate=effective.candidate)


# -------------------------------------------------------------- recovery

@dataclass(frozen=True)
class Latch:
    """Minimal view of the persisted blocker; the state module supplies the real one."""
    sha: str
    version: str
    lane: str
    ticket: int
    attempts: int = 0
    active: bool = False


@dataclass(frozen=True)
class RecoveryRequest:
    kind: str  # "fix" or "infrastructure"
    sha: str
    authorised_by: str
    infrastructure_confirmed: bool = False


@dataclass(frozen=True)
class RecoveryAdmission:
    kind: str
    sha: str
    early_lane: str
    full_verdict_required: bool = True


def admit_recovery(latch: Latch, request: RecoveryRequest, develop: str,
                   is_ancestor: Ancestor) -> RecoveryAdmission:
    if latch.active:
        raise RecoveryRefused("a recovery attempt is already admitted")
    if not request.authorised_by.strip():
        raise RecoveryRefused("recovery needs an explicit authoriser")
    if request.kind == "infrastructure":
        if not request.infrastructure_confirmed:
            raise RecoveryRefused("infrastructure fault is not confirmed")
        if request.sha != latch.sha:
            raise RecoveryRefused("an infrastructure retry reruns the same SHA")
    elif request.kind == "fix":
        if request.sha == latch.sha or not is_ancestor(latch.sha, request.sha):
            raise RecoveryRefused("a fix snapshot must descend from the failed SHA")
        if not is_ancestor(request.sha, develop):
            raise RecoveryRefused("the fix snapshot is not on develop")
    else:
        raise RecoveryRefused(f"unknown recovery kind {request.kind!r}")
    return RecoveryAdmission(request.kind, request.sha, latch.lane)


def start_recovery(latch: Latch, admission: RecoveryAdmission) -> Latch:
    return replace(latch, active=True, sha=admission.sha)


def fail_recovery(latch: Latch, *, lane: str, run: str = "") -> Latch:
    """Same ticket, updated evidence, back to the indefinite hold."""
    return replace(latch, active=False, lane=lane, attempts=latch.attempts + 1)


# ---------------------------------------------------------------- reopen

@dataclass(frozen=True)
class ReopenPlan:
    resolve_blocker: Optional[int]
    release_reservation: bool
    admit: Optional[str]


def reopen(outcome: Outcome, latch: Optional[Latch], develop: str) -> ReopenPlan:
    if not outcome.confirmed or outcome.decision is None:
        raise RecoveryRefused("promotion and any candidate must be confirmed before reopening")
    changed = develop != outcome.decision.sha
    return ReopenPlan(latch.ticket if latch else None, True, develop if changed else None)
