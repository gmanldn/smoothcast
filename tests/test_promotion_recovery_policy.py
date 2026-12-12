"""Hybrid recovery must distinguish proof from mere activity or a newer SHA."""
from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from promotion_recovery_policy import Receipt, refusal  # noqa: E402

A, B, C = "a" * 40, "b" * 40, "c" * 40


def ancestor(old, new):
    return old in (A, B, C) and new in (A, B, C) and old <= new


def blocker(kind="test_failure", **kw):
    return dict(sha=A, run_url="run-1", failure=dict(kind=kind, lane="linux",
                test_ids=["t::a", "t::b"]), **kw)


def proof(**kw):
    return replace(Receipt(A, "run-1", "linux", B, "run-2",
                           frozenset({"t::a", "t::b"})), **kw)


def test_verified_fix_admits_but_new_develop_alone_does_not():
    assert refusal(blocker(), B, "fix", C, ancestor, proof()) is None
    assert refusal(blocker(), B, "fix", C, ancestor, None)


@pytest.mark.parametrize("changes", [
    {"blocked_sha": B}, {"blocked_run": "old"}, {"lane": "windows"},
    {"candidate_sha": C}, {"evidence_run": ""}, {"evidence_run": "run-1"},
    {"passing_ids": frozenset({"t::a"})},
])
def test_stale_wrong_or_incomplete_proof_requires_owner(changes):
    assert refusal(blocker(), B, "fix", C, ancestor, proof(**changes))


def test_ambiguous_failure_needs_owner_and_owner_cannot_bypass_ancestry():
    assert refusal(blocker("build_failure"), B, "fix", C, ancestor, proof())
    assert refusal(blocker("build_failure"), B, "fix", C, ancestor, None,
                   owner_approved=True) is None
    assert refusal(blocker(), C, "fix", B, ancestor, None, owner_approved=True)
    assert refusal(blocker(), A, "fix", C, ancestor, None, owner_approved=True)


def test_infrastructure_retry_requires_positive_classification_and_budget():
    p = proof(candidate_sha=A, infrastructure_confirmed=True)
    assert refusal(blocker("timeout"), A, "infra_retry", C, ancestor, p) is None
    assert refusal(blocker("timeout"), A, "infra_retry", C, ancestor,
                   replace(p, infrastructure_confirmed=False))
    assert refusal(blocker(), A, "infra_retry", C, ancestor, p)
    assert refusal(blocker("timeout", infra_retry_sha=A), A, "infra_retry", C,
                   ancestor, p, owner_approved=True)
    assert refusal(blocker("timeout"), B, "infra_retry", C, ancestor, proof(),
                   owner_approved=True)
