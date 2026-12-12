"""Hybrid recovery decisions over trusted, independently verified CI receipts.

The caller must authenticate the receipt/owner; PR text and CLI flags are not
proof. A decision admits a qualification attempt, never a promotion verdict.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Receipt:
    blocked_sha: str
    blocked_run: str
    lane: str
    candidate_sha: str
    evidence_run: str
    passing_ids: frozenset[str] = frozenset()
    infrastructure_confirmed: bool = False


def refusal(blocker: dict, sha: str, mode: str, develop: str,
            ancestor: Callable[[str, str], bool], receipt: Receipt | None,
            *, owner_approved: bool = False) -> str | None:
    """Return a refusal reason, or None; owner approval cannot bypass fences."""
    blocked = blocker["sha"]
    failure = blocker["failure"]
    if not ancestor(sha, develop):
        return "candidate is not on develop"
    if mode == "fix":
        if sha == blocked or not ancestor(blocked, sha):
            return "fix must descend from blocked SHA"
    elif mode == "infra_retry":
        if sha != blocked or blocker.get("infra_retry_sha") == sha:
            return "same-SHA infrastructure retry unavailable or consumed"
        if failure["kind"] not in ("timeout", "cancelled", "missing_evidence"):
            return "failure is not eligible for infrastructure retry"
    else:
        return "unknown recovery mode"
    if owner_approved:
        return None
    if (receipt is None or not blocker.get("run_url") or not receipt.evidence_run
            or (receipt.blocked_sha, receipt.blocked_run, receipt.lane, receipt.candidate_sha)
            != (blocked, blocker["run_url"], failure["lane"], sha)):
        return "missing or stale verified receipt; owner approval required"
    diagnostics = blocker.get("diagnostics", ())
    if mode == "infra_retry":
        if diagnostics or not receipt.infrastructure_confirmed:
            return "infrastructure fault not fully proved; owner approval required"
        return None
    failed = set(failure.get("test_ids") or ())
    if (failure["kind"] != "test_failure" or not failed
            or receipt.evidence_run == receipt.blocked_run):
        return "relevant failing tests not proved green; owner approval required"
    # A receipt describes one lane, not the whole qualification run. Include
    # every known same-lane failure; anything else needs explicit approval.
    for diagnostic in diagnostics:
        ids = diagnostic.get("test_ids") or ()
        if (diagnostic.get("kind") != "test_failure" or not ids
                or diagnostic.get("lane") != receipt.lane
                or diagnostic.get("run_url") != receipt.blocked_run):
            return "additional failure not covered by receipt; owner approval required"
        failed.update(ids)
    if not failed <= receipt.passing_ids:
        return "relevant failing tests not proved green; owner approval required"
    return None
