"""Read-only shadow replay of qualification runs (adoption evidence).

Minimised fixtures shaped like the Actions jobs API. No network or writes.
"""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import promotion_shadow as sh  # noqa: E402

S = [c * 40 for c in "12345"]


def job(name, conclusion):
    return {"name": name, "conclusion": conclusion}


PLAN_ONLY = [job("Plan qualification", "success"), job("Regressions", "skipped"),
             job("Verify", "skipped"), job("Browser journeys (release evidence)", "skipped"),
             job("Promote test or record red", "skipped")]
GREEN = [job("Plan qualification", "success"),
         job("Regressions / Regression suite (ubuntu-24.04)", "success"),
         job("Regressions / Native macOS advisory (2.7.0)", "failure"),  # advisory never blocks
         job("Verify / Test lane", "success"), job("Verify / Focused behavioural contracts", "skipped"),
         job("Browser journeys (release evidence)", "success"),
         job("Promote test or record red", "success")]
RED = [job("Plan qualification", "success"),
       job("Regressions / Regression suite (windows-2025)", "failure"),
       job("Regressions / Regression suite (ubuntu-24.04)", "failure"),
       job("Verify / Test lane", "success"),
       job("Browser journeys (release evidence)", "success")]
TIMED = [job("Plan qualification", "success"), job("Regressions / Regression suite (ubuntu-24.04)", "success"),
         job("Verify / Test lane", "timed_out"), job("Browser journeys (release evidence)", "success")]


def run(i, jobs, conclusion="success", version="2.7.5", previous="2.7.4"):
    return sh.Run(id=i, sha=S[i % 5], conclusion=conclusion, jobs=jobs, version=version,
                  previous_version=previous)


def test_lane_results_ignore_advisory_and_skipped_matrix_jobs():
    lanes = sh.lane_results(GREEN)
    assert lanes["regressions"] == ("success", True) and lanes["verify"] == ("success", True)


def test_plan_only_success_is_not_promotable():
    row = sh.shadow([run(0, PLAN_ONLY)])[0]
    assert row.verdict == "blocked" and not row.promotable and row.would_promote is None
    assert "skipped" in row.note


def test_green_run_would_promote_without_a_candidate():
    row = sh.shadow([run(1, GREEN)])[0]
    assert row.verdict == "pass" and row.would_promote == S[1] and row.candidate is None


def test_major_green_run_would_create_a_candidate():
    row = sh.shadow([run(2, GREEN, version="3.0.0", previous="2.9.9")])[0]
    assert row.candidate == "Candidate_3.0.0"


def test_red_run_latches_the_lane_and_holds_later_runs():
    rows = sh.shadow([run(3, RED, "failure"), run(4, GREEN)])
    assert rows[0].verdict == "red" and rows[0].would_latch == "regressions"
    assert rows[0].failing == ["Regressions / Regression suite (ubuntu-24.04)",
                               "Regressions / Regression suite (windows-2025)"]
    assert rows[1].gate == "held by CI_BLOCKED" and rows[1].would_promote is None


def test_timed_out_lane_is_blocked_and_never_promotes():
    row = sh.shadow([run(0, TIMED)])[0]
    assert row.verdict == "blocked" and row.would_latch == "verify" and row.would_promote is None


def test_run_without_promotion_job_evidence_is_blocked():
    row = sh.shadow([run(0, [job("Plan qualification", "success")])])[0]
    assert row.verdict == "blocked" and row.would_promote is None


def test_github_reader_has_no_write_surface_and_only_issues_get():
    public = {n for n in dir(sh.ReadOnlyGithub) if not n.startswith("_")}
    assert public == {"get"}
    seen = []
    reader = sh.ReadOnlyGithub(runner=lambda cmd: seen.append(cmd) or '{"ok": 1}')
    assert reader.get("repos/o/r/actions/runs") == {"ok": 1}
    assert seen[0][:4] == ["gh", "api", "-X", "GET"]
    with pytest.raises(ValueError):
        reader.get("repos/o/r/git/refs?x=1 -X POST")


def test_replay_reads_only_and_formats_a_table():
    calls = []

    def get(path):
        calls.append(path)
        if path.endswith("/runs?per_page=10&status=completed"):
            return {"workflow_runs": [{"id": 7, "head_sha": S[1], "conclusion": "success"}]}
        if path.endswith("/runs/7/jobs?per_page=100"):
            return {"jobs": GREEN}
        if "contents/src/version.py" in path:
            import base64
            return {"content": base64.b64encode(b"MAJOR = 2\nMINOR = 7\nPATCH = 5\n").decode()}
        if path.startswith("repos/o/r/commits/"):
            return {"parents": [{"sha": S[0]}]}
        raise AssertionError(path)
    runs = sh.collect("o/r", get, limit=10)
    table = sh.render(sh.shadow(runs))
    assert "would-promote" in table and S[1][:12] in table
    assert all(not c.startswith(("POST", "PATCH")) for c in calls)
