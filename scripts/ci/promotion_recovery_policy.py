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
    if not ancestor(sha, develop):
        return "candidate is not on develop"
    if mode == "fix":
        if sha == blocked or not ancestor(blocked, sha):
            return "fix must descend from blocked SHA"
    elif mode == "infra_retry":
        if sha != blocked or blocker.get("infra_retry_sha") == sha:
            return "same-SHA infrastructure retry unavailable or consumed"
    else:
        return "unknown recovery mode"
    if owner_approved:
        return None
    failure = blocker["failure"]
    if (receipt is None or not blocker.get("run_url") or not receipt.evidence_run
            or (receipt.blocked_sha, receipt.blocked_run, receipt.lane, receipt.candidate_sha)
            != (blocked, blocker["run_url"], failure["lane"], sha)):
        return "missing or stale verified receipt; owner approval required"
    if mode == "infra_retry":
        if (failure["kind"] not in ("timeout", "cancelled", "missing_evidence")
                or not receipt.infrastructure_confirmed):
            return "infrastructure fault not proved; owner approval required"
        return None
    failed = set(failure.get("test_ids") or ())
    if (failure["kind"] != "test_failure" or not failed
            or receipt.evidence_run == receipt.blocked_run
            or not failed <= receipt.passing_ids):
        return "relevant failing tests not proved green; owner approval required"
    return None
