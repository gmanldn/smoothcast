"""Build a recovery Receipt from a later run's own JUnit evidence (#6861).

Pure: the caller downloads the candidate run's artifacts and proves the run
completed on the candidate SHA; this only reads them. It never loosens
``promotion_recovery_policy.refusal``, which still demands that every failing
test id is proved green in the same lane and that the candidate descends from
the blocked SHA. No receipt means the owner must approve, as before.
"""
from __future__ import annotations

from typing import Optional

import promotion_github as pg
import promotion_recovery_policy as policy


def passing_ids(junit_dir: str) -> dict:
    """Test ids proved passing per lane (skipped, failed and errored cases excluded)."""
    failed: dict = {}
    passed: dict = {}
    incomplete: set = set()
    for lane, ident, ok in pg.junit_cases(junit_dir, include_skipped=True, invalid_lanes=incomplete):
        (passed if ok else failed).setdefault(lane, set()).add(ident)
    return {lane: ids - failed.get(lane, set()) for lane, ids in passed.items()
            if lane not in incomplete}


def build_receipt(blocker: dict, candidate_sha: str, evidence_run: str,
                  junit_dir: str) -> Optional[policy.Receipt]:
    """A receipt for the blocked lane, or None when the evidence cannot prove one."""
    failure = blocker.get("failure") or {}
    lane = failure.get("lane")
    if (failure.get("kind") != "test_failure" or not lane
            or not blocker.get("run_url") or not blocker.get("sha")):
        return None
    if not evidence_run or evidence_run == blocker["run_url"]:
        return None
    proved = passing_ids(junit_dir).get(lane)
    if not proved:
        return None
    return policy.Receipt(blocked_sha=blocker["sha"], blocked_run=blocker["run_url"],
                          lane=lane, candidate_sha=candidate_sha,
                          evidence_run=evidence_run, passing_ids=frozenset(proved))
