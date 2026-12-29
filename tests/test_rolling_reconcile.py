"""Missed and failed rolling builds are recovered a bounded number of times (#10361)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
import yaml

from scripts.ci import rolling_reconcile as rr

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
NEW, OLD = "a" * 40, "b" * 40
WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def run(conclusion="failure", *, sha=NEW, status="completed", attempt=1, ago=600, run_id=1):
    return {"id": run_id, "head_sha": sha, "status": status, "conclusion": conclusion,
            "run_attempt": attempt, "updated_at": (NOW - timedelta(minutes=ago)).isoformat()}


def decide(*runs, bumped=600):
    return rr.decide(list(runs), covering={NEW}, bumped_at=NOW - timedelta(minutes=bumped), now=NOW)


def test_a_missed_push_starts_one_build_after_a_short_grace():
    assert decide(run("success", sha=OLD))[0] == "dispatch"
    assert decide(run("success", sha=OLD), bumped=5)[0] == "wait"


def test_a_built_version_and_an_active_build_are_left_alone():
    assert decide(run("success"))[0] == "ok"
    assert decide(run(ago=900), run("success", run_id=2))[0] == "ok"
    for status in ("queued", "in_progress", "pending"):
        assert decide(run(None, sha=OLD, status=status))[0] == "wait"


def test_an_older_failure_is_never_retried():
    assert decide(run("success"), run(sha=OLD, run_id=2))[0] == "ok"
    assert decide(run(sha=OLD, run_id=2))[0] == "dispatch"  # the newest version, not run 2


@pytest.mark.parametrize("attempt, wait", [(1, 15), (2, 30)])
def test_retries_back_off(attempt, wait):
    assert decide(run(attempt=attempt, ago=wait - 1))[0] == "wait"
    assert decide(run(attempt=attempt, ago=wait + 1)) == ("rerun", f"attempt {attempt} ended as failure", 1)


def test_retries_stop_and_say_so():
    assert decide(run(attempt=3))[0] == "stop"
    assert decide(run(attempt=2), run(run_id=2))[0] == "stop"  # attempts add up across runs


@pytest.mark.parametrize("runs, code, posted", [
    ([run("success")], 0, []),
    ([], 0, ["workflows/rolling-native-installers.yml/dispatches"]),
    ([run()], 0, ["runs/1/rerun-failed-jobs"]),
    ([run("cancelled")], 0, ["runs/1/rerun"]),
    ([run(attempt=3)], 1, []),
])
def test_each_decision_makes_only_its_own_request(monkeypatch, runs, code, posted):
    calls = []

    def fake(*args):
        if args[:2] == ("git", "log"):
            return NEW
        if args[0] == "git":
            return "" if args[1] == "rev-list" else "2026-01-01T00:00:00+00:00"
        if "--method" in args:
            calls.append(args[4].split("/actions/")[1])
            return ""
        return json.dumps([{**item, "updated_at": "2026-01-01T00:00:00Z"} for item in runs])
    monkeypatch.setattr(rr, "_output", fake)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert rr.main(["--repo", "o/r", "--dry-run"]) == code
    assert calls == []
    assert rr.main(["--repo", "o/r"]) == code
    assert calls == posted


def test_recovery_workflow_cannot_publish_and_runs_on_a_schedule():
    config = yaml.load((WORKFLOWS / "rolling-native-reconcile.yml").read_text(encoding="utf-8"),
                       Loader=yaml.BaseLoader)
    assert config["on"]["schedule"]
    assert config["permissions"] == {"contents": "read", "actions": "write"}
    assert all("permissions" not in job for job in config["jobs"].values())
    assert (WORKFLOWS / rr.WORKFLOW).is_file()
