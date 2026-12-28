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

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import tempfile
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
    created = refs.create(name, sha)
    observed = refs.get(name)
    if observed == sha:
        return "created" if created else "exists"
    if observed is None:
        raise CandidateConflict(f"{name} is missing after candidate creation; readback unconfirmed")
    raise CandidateConflict(f"{name} already names a different commit")


@dataclass(frozen=True)
class Outcome:
    confirmed: bool
    decision: Optional[Decision]
    reason: str = ""
    candidate: Optional[str] = None
    needs_recovery: bool = False
    resolved_ticket: Optional[int] = None


def builds_ok(builds: dict[str, str]) -> bool:
    return bool(builds) and all(result == "success" for result in builds.values())


def prepare(decision: Decision, builds: dict[str, str], store: Store) -> tuple[Optional[Decision], str]:
    """Return the decision to act on, recorded durably BEFORE any ref moves.

    A recorded decision wins on replay: once test has moved, the "previous tip"
    of a recomputed decision would be the SHA itself. (None, reason) refuses.
    """
    recorded = store.get(decision.sha)
    effective = recorded or decision
    if effective.candidate and not builds_ok(builds):
        return None, "MAJOR transition needs every required build to succeed"
    if recorded is None:
        store.put(effective)
    return effective, ""


def complete(decision: Decision, refs: Refs, release: Optional[Callable[[str], Optional[int]]] = None) -> Outcome:
    """After test names the SHA: create any candidate, then release the reservation.

    A conflicting candidate ref stops here; nothing is released, so admission
    stays closed until recovery.
    """
    if refs.get(TEST) != decision.sha:
        return Outcome(False, decision, "test does not name the exact qualified SHA",
                       needs_recovery=True)
    if decision.candidate:
        try:
            ensure_candidate(refs, decision.candidate, decision.sha)
        except CandidateConflict as exc:
            return Outcome(False, decision, str(exc), needs_recovery=True)
        # Ref creation is a separate remote mutation; test must still name the
        # same snapshot before we clear a durable reservation or CI_BLOCKED.
        if refs.get(TEST) != decision.sha:
            return Outcome(False, decision, "test moved during candidate finalisation",
                           needs_recovery=True)
    resolved = release(decision.sha) if release else None
    return Outcome(True, decision, "promoted", candidate=decision.candidate, resolved_ticket=resolved)


def promote(decision: Decision, builds: dict[str, str], refs: Refs, store: Store,
            is_ancestor: Optional[Ancestor] = None,
            release: Optional[Callable[[str], Optional[int]]] = None) -> Outcome:
    """Promote the exact qualified SHA. Idempotent on replay."""
    effective, reason = prepare(decision, builds, store) if refs.get(TEST) is not None else (None, "test does not exist")
    if effective is None:
        return Outcome(False, store.get(decision.sha) or decision, reason)
    tip = refs.get(TEST)
    if tip != effective.sha:
        if is_ancestor and not is_ancestor(tip, effective.sha):
            return Outcome(False, effective, "test is not an ancestor of the qualified SHA")
        refs.fast_forward(TEST, effective.sha)
        if refs.get(TEST) != effective.sha:
            return Outcome(False, effective, "test does not name the qualified SHA after the update")
    return complete(effective, refs, release)


class MemoryStore:
    def __init__(self):
        self.records: dict[str, Decision] = {}

    def get(self, sha: str) -> Optional[Decision]:
        return self.records.get(sha)

    def put(self, decision: Decision) -> None:
        self.records[decision.sha] = decision


class DecisionStore:
    """Durable decisions keyed by SHA (atomic JSON file); a replay reads the same record."""

    def __init__(self, path):
        self.path = Path(path)

    def _all(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def get(self, sha: str) -> Optional[Decision]:
        raw = self._all().get(sha)
        return Decision(**raw) if raw else None

    def put(self, decision: Decision) -> None:
        data = self._all()
        data[decision.sha] = asdict(decision)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".decision-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


class GithubRefs:
    """Refs over the GitHub API; ``api`` is promote_test.api-shaped and injectable."""

    def __init__(self, repo: str, api: Callable):
        self.repo, self.api = repo, api

    def get(self, name: str) -> Optional[str]:
        found = self.api(f"repos/{self.repo}/git/ref/heads/{name}", ok_missing=True)
        return found["object"]["sha"] if found else None

    def fast_forward(self, name: str, sha: str) -> None:
        self.api(f"repos/{self.repo}/git/refs/heads/{name}", "PATCH", {"sha": sha, "force": False})

    def create(self, name: str, sha: str) -> bool:
        return self.api(f"repos/{self.repo}/git/refs", "POST",
                        {"ref": f"refs/heads/{name}", "sha": sha}, ok_missing=True) is not None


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


def latch_from_status(status: dict) -> Optional[Latch]:
    """Adapt ``PromotionState.status()``; None unless the hold is latched.

    State transitions (begin_recovery, record_failure keeping the same ticket,
    release) belong to promotion_state; this module only decides authorisation.
    """
    blocker = status.get("blocker")
    if status.get("state") != "LATCHED" or not blocker:
        return None
    return Latch(blocker["sha"], blocker["version"], blocker["failure"]["lane"],
                 blocker["ticket"], blocker["attempts"], bool(status.get("recovery")))


# ---------------------------------------------------------------- reopen

@dataclass(frozen=True)
class ReopenPlan:
    resolve_blocker: Optional[int]
    release_reservation: bool
    admit: Optional[str]


def reopen(outcome: Outcome, develop: str) -> ReopenPlan:
    """Promotion (and any candidate) confirmed and the reservation released."""
    if not outcome.confirmed or outcome.decision is None:
        raise RecoveryRefused("promotion and any candidate must be confirmed before reopening")
    changed = develop != outcome.decision.sha
    return ReopenPlan(outcome.resolved_ticket, True, develop if changed else None)


# ------------------------------------------------------------------- CLI
# Exit codes a workflow step can branch on: 0 done, 10 reopen but nothing new to
# admit (wait for develop to change), 3 refused (JSON "reason"), 2 not latched.
# Output is one JSON object on stdout; the recorded decision/state are the inputs.

REFUSED, NOT_LATCHED, WAIT = 3, 2, 10


def _git_ancestor(old: str, new: str) -> bool:
    import subprocess
    code = subprocess.run(["git", "merge-base", "--is-ancestor", old, new],
                          capture_output=True, timeout=120).returncode
    if code not in (0, 1):
        raise RecoveryRefused(f"cannot compare {old[:12]} and {new[:12]}")
    return code == 0


def _run_ended(run_url: str) -> bool:
    """True only when GitHub says the workflow run behind ``run_url`` has completed.

    Any doubt (no id, no token, API error) reads as "still live": the slot is
    never reclaimed on a guess.
    """
    import subprocess
    match = re.search(r"/actions/runs/(\d+)", run_url or "")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not match or not repo:
        return False
    try:
        got = subprocess.run(["gh", "api", f"repos/{repo}/actions/runs/{match.group(1)}",
                              "--jq", ".status"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return got.returncode == 0 and got.stdout.strip() == "completed"


def _reclaim_dead_attempt(state, ended: Callable[[str], bool], current_run: Optional[str]) -> None:
    """Return a recovery slot held by a run that already ended to the hold.

    A cancelled run never reports its own failure, so its slot would block every
    later attempt. It is recorded as a ``cancelled`` failure of that attempt.
    """
    held = state.status().get("recovery")
    url = held and held.get("run_url")
    if not url or url == current_run or not ended(url):
        return
    state.record_failure(held["sha"], "cancelled", "qualify", run_url=url)


def _emit(payload: dict, code: int) -> int:
    print(json.dumps(payload, sort_keys=True))
    return code


def _cmd_recover(args, ancestor: Ancestor, ended: Callable[[str], bool] = None) -> int:
    import promotion_state as ps
    state = ps.PromotionState(ps.FileStore(args.state))
    _reclaim_dead_attempt(state, ended or _run_ended, args.run_url)
    latch = latch_from_status(state.status())
    if latch is None:
        return _emit({"admitted": False, "reason": "no latched hold to recover from"}, NOT_LATCHED)
    kind = "infrastructure" if args.mode == "infra_retry" else "fix"
    try:
        adm = admit_recovery(latch, RecoveryRequest(kind, args.sha, args.authorised_by,
                                                    args.confirmed_infrastructure), args.develop, ancestor)
        state.begin_recovery(args.sha, args.version, args.authorised_by, args.mode, args.run_url)
    except (RecoveryRefused, ps.StateError) as exc:
        return _emit({"admitted": False, "reason": str(exc)}, REFUSED)
    return _emit({"admitted": True, "sha": adm.sha, "mode": args.mode, "early_lane": adm.early_lane,
                  "full_verdict_required": adm.full_verdict_required, "ticket": latch.ticket}, 0)


def _cmd_reopen(args, ancestor: Ancestor) -> int:
    import promotion_state as ps
    decision = DecisionStore(args.decision_store).get(args.sha)
    if decision is None:
        return _emit({"reason": "no recorded decision for this SHA"}, REFUSED)
    if args.test_tip != args.sha:
        return _emit({"reason": "test does not name the promoted SHA"}, REFUSED)
    if decision.candidate and args.candidate_tip != args.sha:
        return _emit({"reason": f"{decision.candidate} is not confirmed at the promoted SHA"}, REFUSED)
    if ps.PromotionState(ps.FileStore(args.state)).status()["state"] != "IDLE":
        return _emit({"reason": "reservation or hold is still active; release it first"}, REFUSED)
    try:
        plan = reopen(Outcome(True, decision, "promoted", decision.candidate,
                              resolved_ticket=args.resolved_ticket), args.develop)
    except RecoveryRefused as exc:
        return _emit({"reason": str(exc)}, REFUSED)
    return _emit({"resolve_blocker": plan.resolve_blocker,
                  "release_reservation": plan.release_reservation, "admit": plan.admit},
                 0 if plan.admit else WAIT)


def main(argv: Optional[list] = None, ancestor: Optional[Ancestor] = None,
         run_ended: Optional[Callable[[str], bool]] = None) -> int:
    import argparse
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    rec = sub.add_parser("recover")
    rec.add_argument("--state", type=Path, required=True)
    rec.add_argument("--mode", choices=("fix", "infra_retry"), required=True)
    rec.add_argument("--sha", required=True)
    rec.add_argument("--version", required=True)
    rec.add_argument("--authorised-by", required=True)
    rec.add_argument("--develop", required=True, help="official develop tip")
    rec.add_argument("--confirmed-infrastructure", action="store_true")
    rec.add_argument("--run-url")
    reo = sub.add_parser("reopen")
    reo.add_argument("--state", type=Path, required=True)
    reo.add_argument("--decision-store", type=Path, required=True)
    reo.add_argument("--sha", required=True)
    reo.add_argument("--test-tip", required=True, help="test read back after promotion")
    reo.add_argument("--candidate-tip", help="candidate ref read back (MAJOR only)")
    reo.add_argument("--develop", required=True, help="official develop tip")
    reo.add_argument("--resolved-ticket", type=int)
    args = parser.parse_args(argv)
    check = ancestor or _git_ancestor
    if args.cmd == "recover":
        return _cmd_recover(args, check, run_ended)
    return _cmd_reopen(args, check)


if __name__ == "__main__":
    raise SystemExit(main())
