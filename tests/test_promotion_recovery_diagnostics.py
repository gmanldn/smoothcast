"""Recovery policy categories: known reds must not disappear behind first failure."""
from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from promotion_recovery_policy import Receipt, refusal  # noqa: E402

A, B, C = "a" * 40, "b" * 40, "c" * 40


def ancestor(old, new):
    return old in (A, B, C) and new in (A, B, C) and old <= new


def failure(**changes):
    return dict(kind="test_failure", lane="linux", run_url="run-1",
                test_ids=["t::b"]) | changes


def blocked(*diagnostics, kind="test_failure", **changes):
    return dict(sha=A, run_url="run-1", failure=failure(kind=kind, test_ids=["t::a"]),
                diagnostics=list(diagnostics)) | changes


PROOF = Receipt(A, "run-1", "linux", B, "run-2", frozenset({"t::a", "t::b"}))


def decide(blocker, proof=PROOF, *, owner=False, sha=B, mode="fix", develop=C):
    return refusal(blocker, sha, mode, develop, ancestor, proof, owner_approved=owner)


@pytest.mark.parametrize("diagnostics", [[], [failure()], [failure(), failure(test_ids=["t::a"])]])
def test_complete_same_lane_evidence_admits(diagnostics):
    assert decide(blocked(*diagnostics)) is None


@pytest.mark.parametrize("diagnostic", [
    failure(lane="windows"), failure(run_url="old"), failure(run_url=None),
    failure(kind="build_failure"), failure(kind="timeout"),
    failure(kind="cancelled"), failure(kind="missing_evidence"),
    failure(test_ids=[]), failure(test_ids=["t::unproved"]),
])
def test_every_unproved_diagnostic_category_requires_owner(diagnostic):
    assert decide(blocked(diagnostic))
    assert decide(blocked(diagnostic), owner=True) is None


@pytest.mark.parametrize("ids", [frozenset(), frozenset({"t::a"}), frozenset({"t::b"})])
def test_partial_same_lane_evidence_cannot_authorise(ids):
    assert decide(blocked(failure()), replace(PROOF, passing_ids=ids))


@pytest.mark.parametrize("kind", ["test_failure", "build_failure"])
def test_owner_cannot_override_infrastructure_kind_fence(kind):
    assert decide(blocked(kind=kind), owner=True, sha=A, mode="infra_retry")


@pytest.mark.parametrize("kind", ["timeout", "cancelled", "missing_evidence"])
def test_infrastructure_retry_requires_no_unresolved_diagnostics(kind):
    receipt = replace(PROOF, candidate_sha=A, infrastructure_confirmed=True)
    assert decide(blocked(kind=kind), receipt, sha=A, mode="infra_retry") is None
    assert decide(blocked(failure(), kind=kind), receipt, sha=A, mode="infra_retry")
    assert decide(blocked(kind=kind, infra_retry_sha=A), receipt, owner=True,
                  sha=A, mode="infra_retry")


def test_owner_still_cannot_override_fix_ancestry():
    assert decide(blocked(failure()), owner=True, sha=A)
    assert decide(blocked(failure()), owner=True, sha=C, develop=B)
