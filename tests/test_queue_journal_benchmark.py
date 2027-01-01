"""#9375: the queue journal ratchet's gate logic (no timing assumptions)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import queue_journal_benchmark as qjb


def report(one=10.0, eight=20.0, per_commit=7.0, runner="hosted"):
    return {"schema": 1, "runner": runner,
            "writers": {"1": {"p95_ms": one}, "8": {"p95_ms": eight, "edits_per_commit": per_commit}}}


def test_budgets_and_grouping_are_gated():
    assert qjb.evaluate(report()) == []
    problems = qjb.evaluate(report(one=16, eight=26, per_commit=3.9))
    assert len(problems) == 3
    assert qjb.evaluate(report(one=16, eight=26), slack=3.0) == []


def test_p95_more_than_30_percent_over_the_baseline_fails_on_the_same_runner_only():
    base = report(one=8.0, eight=15.0)
    assert qjb.evaluate(report(one=10.4, eight=19.5), base) == []
    assert any("regressed 8.0 -> 10.5" in p for p in qjb.evaluate(report(one=10.5, eight=15), base))
    assert qjb.evaluate(report(one=14, eight=24, runner="local"), base) == []


def gated(*reports, **options):
    """The gate's verdict on these reports in turn, and how many it asked for."""
    left = list(reports)
    _last, problems = qjb.gate("hosted", report(one=4.0, eight=5.0), measure=lambda _runner: left.pop(0), **options)
    return bool(problems), len(reports) - len(left)


def test_one_slow_run_is_measured_again_but_slower_code_still_fails():
    good, slow = report(one=4.0, eight=5.0), report(one=11.1, eight=5.0)
    assert gated(good, slow) == (False, 1)
    assert gated(slow, slow, good) == (False, 3)
    assert gated(slow, slow, slow, good) == (True, 3)


def test_a_missed_budget_is_never_measured_again():
    good = report(one=4.0, eight=5.0)
    assert gated(report(one=15.1, eight=5.0), good) == (True, 1)
    assert gated(report(one=4.0, eight=5.0, per_commit=3.9), good) == (True, 1)
    assert gated(report(one=45.1, eight=5.0), good, slack=3.0) == (True, 1)


def test_the_committed_baseline_is_complete():
    baseline = json.loads(qjb.BASELINE.read_text(encoding="utf-8"))
    assert baseline["schema"] == qjb.SCHEMA and set(baseline["writers"]) == set(qjb.BUDGET_P95_MS)
    assert all(row["edits"] == qjb.MOVES and row["p95_ms"] > 0 for row in baseline["writers"].values())
    assert baseline["writers"]["8"]["edits_per_commit"] >= qjb.MIN_EDITS_PER_COMMIT


def test_the_committed_baseline_is_hosted_and_within_every_budget():
    """The ratchet compares like runners only, so a local baseline guards nothing on hosted runs."""
    baseline = json.loads(qjb.BASELINE.read_text(encoding="utf-8"))
    assert baseline["runner"] == "github-hosted"
    assert qjb.evaluate(baseline) == []


def test_the_benchmark_counts_edits_and_shared_syncs(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_BENCHMARK_DIR", str(tmp_path))
    row = qjb.measure(8, 80)
    syncs = 2 if os.name == "nt" else 3  # Windows cannot sync the folder itself
    assert row["edits"] == 80 and 0 < row["commits"] <= 80 and row["fsync_calls"] == syncs * row["commits"]
    assert list(tmp_path.iterdir()) == []
