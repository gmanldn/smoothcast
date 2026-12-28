"""A run whose plan declined to qualify must say so; it is not a pass."""
from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "qualify-test.yml"
JOBS = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def test_plan_declares_a_reason_output():
    assert JOBS["plan"]["outputs"]["reason"] == "${{ steps.plan.outputs.reason }}"


def test_plan_only_notice_is_conditioned_on_declined_plan_and_does_not_gate():
    job = JOBS["plan-only"]
    assert "plan" in job["needs"]
    cond = " ".join(job["if"].split())
    assert "needs.plan.outputs.qualify != 'true'" in cond
    assert "always()" in cond
    assert "continue-on-error" not in job or job["continue-on-error"] is True
    run = "\n".join(s.get("run", "") for s in job["steps"])
    assert "::notice::plan-only:" in run and "needs.plan.outputs.reason" in yaml.dump(job)
    assert "exit 1" not in run
