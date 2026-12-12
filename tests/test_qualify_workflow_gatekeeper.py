"""Structure of the promotion gatekeeper wiring in qualify-test.yml."""
from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "qualify-test.yml"
DOC = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
JOBS = DOC["jobs"]
LANES = ("browser-shards", "browser-journeys", "regressions", "verify", "strict-release")


def steps(job):
    return JOBS[job]["steps"]


def test_plan_reserves_after_planning_and_gates_every_lane_on_the_reservation():
    ids = [s.get("id") for s in steps("plan")]
    assert ids.index("reserve") > ids.index("plan")
    assert JOBS["plan"]["outputs"]["qualify"] == "${{ steps.reserve.outputs.qualify }}"
    reserve = next(s for s in steps("plan") if s.get("id") == "reserve")
    assert "promotion_github.py" in reserve["run"] and " admit " in reserve["run"]
    assert reserve["env"]["GH_TOKEN"] == "${{ github.token }}"
    perms = JOBS["plan"]["permissions"]
    assert perms["issues"] == "write" and perms["contents"] == "read"


def test_reservation_precedes_every_lane_by_dependency():
    for lane in ("browser-shards", "regressions", "verify"):
        assert "plan" in (JOBS[lane]["needs"] if isinstance(JOBS[lane]["needs"], list) else [JOBS[lane]["needs"]])
        assert "needs.plan.outputs.qualify == 'true'" in JOBS[lane]["if"]


def test_held_admission_never_marks_qualify_true():
    reserve = next(s for s in steps("plan") if s.get("id") == "reserve")
    run = reserve["run"]
    assert "qualify=false" in run and "admitted=true" in run


def test_gatekeeper_runs_even_when_cancelled_after_every_lane_and_promotion():
    job = JOBS["gatekeeper"]
    for need in ("plan", *LANES[1:], "promote", "report-incomplete"):
        assert need in job["needs"]
    cond = " ".join(job["if"].split())
    assert "always()" in cond and "!cancelled()" not in cond
    assert "needs.plan.outputs.qualify == 'true'" in cond
    assert job["permissions"]["issues"] == "write"
    text = yaml.dump(job["steps"])
    assert "conclude" in text and "--lane" in text and "red-recorded" in text
    assert "continue-on-error" not in job


def test_next_cycle_waits_for_the_gatekeeper_and_is_not_timer_driven():
    assert "gatekeeper" in JOBS["continue-qualification"]["needs"]
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "retry" not in JOBS["gatekeeper"]["name"].lower()
    assert "expire" not in text.lower().split("gatekeeper:")[1].split("continue-qualification:")[0]
