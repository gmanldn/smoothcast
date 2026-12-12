"""Promotion lane deadlines come from observed successful runs and leave a diagnostic record."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "ci"))
import lane_deadlines as ld  # noqa: E402
import promote_test  # noqa: E402
import qualify_baseline as qb  # noqa: E402


def _job(name, label, startup, execute, upload, conclusion="success"):
    t = [0]

    def step(step_name, seconds, result="success"):
        begin = t[0]
        t[0] += seconds
        return {"name": step_name, "conclusion": result,
                "started_at": f"2026-12-12T00:{begin // 60:02d}:{begin % 60:02d}Z",
                "completed_at": f"2026-12-12T00:{t[0] // 60:02d}:{t[0] % 60:02d}Z"}
    steps = [step("Set up job", startup // 2), step("Install the application", startup - startup // 2),
             step("Run tests", execute), step("Preserve evidence", upload)]
    return {"name": name, "labels": [label], "status": "completed", "conclusion": conclusion, "steps": steps}


def test_lane_and_platform_drop_matrix_values():
    assert ld.lane_of("Browser shard (3)") == "Browser shard"
    assert ld.lane_of("Verify / Setup contract (macos-15)") == "Verify / Setup contract"
    assert ld.platform_of(["windows-2025"]) == "windows" and ld.platform_of(["macos-15"]) == "macos"
    assert ld.platform_of([]) == "unknown"


def test_steps_split_into_startup_execution_and_upload():
    assert ld.job_phases(_job("x", "ubuntu-24.04", 60, 300, 20)) == {"startup": 60, "execution": 300, "upload": 20}


def test_only_successful_complete_jobs_set_deadlines():
    assert ld.job_phases(_job("x", "ubuntu-24.04", 10, 10, 10, conclusion="failure")) is None
    assert ld.job_phases(_job("x", "ubuntu-24.04", 10, 10, 10, conclusion="cancelled")) is None
    broken = _job("x", "ubuntu-24.04", 10, 10, 10)
    broken["steps"][2]["completed_at"] = "garbage"
    assert ld.job_phases(broken) is None


def test_deadlines_have_headroom_floors_and_per_platform_buckets():
    jobs = [_job("Lane (a)", "ubuntu-24.04", 60, 600, 30) for _ in range(6)]
    jobs += [_job("Lane (b)", "windows-2025", 120, 1500, 60) for _ in range(6)]
    jobs += [_job("Rare", "ubuntu-24.04", 1, 1, 1) for _ in range(2)]
    lanes = ld.summarise(jobs)
    assert "Rare" not in lanes, "too few successes never set a deadline"
    linux, windows = lanes["Lane"]["linux"], lanes["Lane"]["windows"]
    assert linux["execution_min"] == 20 and windows["execution_min"] == 50  # 2x observed
    assert linux["startup_min"] == ld.FLOOR_MINUTES["startup"] and linux["upload_min"] == ld.FLOOR_MINUTES["upload"]
    assert windows["job_min"] == sum(windows[f"{p}_min"] for p in ld.PHASES)


def test_slowest_observed_success_is_always_cleared():
    jobs = [_job("Lane", "ubuntu-24.04", 10, 100, 10) for _ in range(19)]
    jobs.append(_job("Lane", "ubuntu-24.04", 10, 3000, 10))
    entry = ld.summarise(jobs)["Lane"]["linux"]
    assert entry["execution_min"] * 60 >= 3000 * ld.MAX_HEADROOM


def test_upload_budget_is_capped():
    assert ld.budget_minutes("upload", 100000) == ld.UPLOAD_CAP_MINUTES


def _checked_in():
    return ld.load()


def test_checked_in_data_is_readable_and_budgets_each_phase_separately():
    data = _checked_in()
    shard = ld.deadline(data, "Browser shard", "linux")
    assert shard and shard["samples"] >= ld.MIN_SAMPLES
    for phase in ld.PHASES:
        assert shard[f"{phase}_min"] >= ld.FLOOR_MINUTES[phase]
        assert shard[f"{phase}_min"] * 60 >= shard[f"{phase}_p95_s"]


@pytest.mark.parametrize("lane", sorted(ld.LANE_JOBS))
def test_workflow_deadlines_leave_a_diagnostic_record(lane):
    data = _checked_in()
    file, job_id, platform = ld.LANE_JOBS[lane]
    budget = ld.deadline(data, lane, platform)
    if budget is None:
        pytest.skip("no observed successes yet; the existing deadline stands")
    job = yaml.safe_load((REPO / ".github" / "workflows" / file).read_text(encoding="utf-8"))["jobs"][job_id]
    assert ld.workflow_problems(job, budget, lane) == []


def test_workflow_problems_flag_unbounded_or_skippable_uploads():
    budget = {"startup_min": 5, "execution_min": 10, "upload_min": 3, "job_min": 18}
    good = {"timeout-minutes": 20, "steps": [
        {"name": "Run", "timeout-minutes": 10},
        {"name": "Preserve", "if": "always()", "timeout-minutes": 5, "uses": "actions/upload-artifact@x"}]}
    assert ld.workflow_problems(good, budget) == []
    bad = json.loads(json.dumps(good))
    bad["steps"][1].pop("if")
    bad["steps"][1].pop("timeout-minutes")
    assert len(ld.workflow_problems(bad, budget)) == 2
    bad = json.loads(json.dumps(good))
    bad["steps"][0]["timeout-minutes"] = 19  # execution may consume the upload's time
    assert any("no time" in p for p in ld.workflow_problems(bad, budget))
    assert any("below observed" in p for p in ld.workflow_problems({**good, "timeout-minutes": 9}, budget))


@pytest.mark.parametrize("result", ["timed_out", "cancelled", "skipped", None, "weird"])
def test_a_timed_out_or_cancelled_lane_never_supplies_a_pass(result):
    assert ld.lane_verdict(result, True) == ld.BLOCKED
    assert ld.promotion_verdict(["a", "b"], {"a": ("success", True), "b": (result, True)}) == ld.BLOCKED


def test_evidence_is_required_and_a_timeout_marker_in_it_blocks():
    assert ld.lane_verdict("success", False) == ld.BLOCKED
    assert ld.lane_verdict("success", True, evidence_timed_out=True) == ld.BLOCKED
    assert ld.lane_verdict("failure", True) == ld.RED
    assert ld.promotion_verdict(["a", "b"], {"a": ("success", True)}) == ld.BLOCKED, "missing lane"
    assert ld.promotion_verdict([], {}) == ld.BLOCKED
    assert ld.promotion_verdict(["a"], {"a": ("success", True)}) == ld.PASS
    assert ld.promotion_verdict(["a", "b"], {"a": ("success", True), "b": ("failure", True)}) == ld.RED


@pytest.mark.parametrize("conclusion", ["timed_out", "cancelled", None])
def test_existing_promotion_judgement_agrees_a_timeout_never_promotes(conclusion):
    lanes = {name: "success" for name in qb.REQUIRED_JOBS}
    lanes[qb.REQUIRED_JOBS[0]] = conclusion
    assert not promote_test.qualified({k: v or "missing" for k, v in lanes.items()})
    verdict = qb.evaluate(lanes, {job: frozenset() for job in lanes}, {})
    assert not verdict.ok
