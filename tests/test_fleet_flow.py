"""Offline evidence tests for engineering flow reporting."""
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import fleet_flow as f

START = "2026-12-02T00:00:00Z"
DAY = "2026-12-03T04:00:00Z"
END = datetime(2026, 12, 3, 6, tzinfo=timezone.utc)


def issue(n, created=DAY, closed=None, **extra):
    return {"number": n, "created_at": created, "closed_at": closed,
            "state": "closed" if closed else "open", "labels": [], **extra}


def pr(n, ticket=42, merged=DAY, repo=f.REPO, base="develop", branch=None, **extra):
    return {"number": n, "created_at": START, "merged_at": merged,
            "state": "closed" if merged else "open", "labels": [],
            "head": {"ref": branch or f"sc/issue-{ticket}-a", "repo": {"full_name": repo}},
            "base": {"ref": base}, **extra}


def test_flow_distinguishes_issues_prs_and_distinct_tickets():
    reopened = issue(3, START)
    reopened["closed_at"] = DAY  # open state wins
    waiting = issue(4)
    waiting["labels"] = [{"name": "awaiting-verification"}]
    issues = [issue(1, START, DAY), issue(2), reopened, waiting,
              issue(9, pull_request={})]
    prs = [pr(10), pr(11), pr(12, ticket=43), pr(13, repo="fork/smoothcast"),
           pr(14, base="main"), pr(15, branch="release/patch"), pr(16, merged=None)]
    pending = pr(17, merged=None)
    pending["labels"] = [{"name": "sc-integration-ready"}]
    report = f.summarise(issues, [reopened, waiting, issue(9, pull_request={})], prs,
                         [pending, pr(18, merged=None, ticket=42)], f.stamp(START), END)
    today = report["daily"]["2026-12-03"]
    assert today == {"opened": 2, "latest_closed": 1, "merged_ticket_prs": 3,
                     "tickets_integrated": 2, "net_observed_opened": 1}
    assert report["distinct_tickets_integrated"] == 2
    assert report["current_open_issues"] == 2
    assert report["awaiting_verification_label"] == 1
    assert report["pending_ticket_prs"] == 2 and report["pending_distinct_tickets"] == 1
    assert report["serial_queue_label"] == 1 and report["oldest_pending_pr_age_hours"] == 30
    assert "do not independently prove" in f.human(report)


def test_pages_fail_closed_on_saturation_or_repeated_rows():
    batch = [{"number": n} for n in range(1, 101)]
    with pytest.raises(ValueError, match="pagination bound"):
        f.pages("issues?state=open", 1, fetch=lambda p: batch)
    with pytest.raises(ValueError, match="pagination moved"):
        f.pages("issues?state=open", 2, fetch=lambda p: batch)
    assert f.pages("issues?state=open", 2, fetch=lambda p: batch if p.endswith("page=1") else []) == batch


def test_pr_cutoff_and_order():
    rows = [{"number": 1, "updated_at": DAY}, {"number": 2, "updated_at": "2026-12-01T00:00:00Z"}]
    assert f.pages("pulls?state=all", 1, cutoff=f.stamp(START), fetch=lambda p: rows) == rows[:1]
    rows[1]["updated_at"] = "2026-12-03T05:00:00Z"
    with pytest.raises(ValueError, match="order changed"):
        f.pages("pulls?state=all", 1, cutoff=f.stamp(START), fetch=lambda p: rows)


def test_collect_includes_old_pending_prs_separately():
    calls = []
    def fetch(path):
        calls.append(path)
        if "/pulls?state=open" in path:
            return [pr(1, merged=None)]
        return []
    report = f.collect(1, 2, END, fetch=fetch)
    assert report["start_utc"] == "2026-12-03T00:00:00+00:00"
    assert report["pending_ticket_prs"] == 1
    assert report["distinct_tickets_integrated"] == 0
    assert len(calls) == 4


def test_pr_opened_after_cutoff_is_ignored_not_fatal():
    late = pr(20, merged=None, created_at="2026-12-03T07:00:00Z")
    report = f.summarise([], [], [], [late, pr(21, merged=None)], f.stamp(START), END)
    assert report["pending_ticket_prs"] == 1
    assert report["oldest_pending_pr_age_hours"] == 30


def test_no_pending_prs_renders_na_not_none():
    report = f.summarise([], [], [], [], f.stamp(START), END)
    assert report["oldest_pending_pr_age_hours"] is None
    assert "n/a" in f.human(report) and "None" not in f.human(report)


def test_invalid_rows_and_naive_timestamps_are_rejected():
    with pytest.raises(ValueError):
        f.stamp("2026-12-03T00:00:00")
    with pytest.raises(ValueError, match="invalid GitHub row"):
        f.pages("issues?x=1", 1, fetch=lambda p: [{"number": True}])
    with pytest.raises(ValueError, match="invalid GitHub page"):
        f.pages("issues?x=1", 1, fetch=lambda p: {"message": "rate limited"})



def test_latency_nearest_rank_and_empty():
    assert f.latency_summary([]) == {"samples": 0, "median_seconds": None, "p95_seconds": None}
    assert f.latency_summary(range(1, 21)) == {
        "samples": 20, "median_seconds": 10.5, "p95_seconds": 19}


def test_delivery_cohorts_count_only_merged_ticket_prs():
    queued = pr(1, created_at="2026-12-03T03:59:00Z",
                labels=[{"name": "sc-integration-ready"}])
    other = pr(2, created_at="2026-12-03T03:57:00Z")
    malformed = pr(3, created_at="2026-12-03T05:00:00Z")
    report = f.summarise([], [], [queued, other, malformed, pr(4, merged=None),
                                   pr(5, repo="fork/smoothcast")], [], f.stamp(START), END)
    assert report["pr_open_to_merge"]["all"] == {
        "samples": 2, "median_seconds": 120.0, "p95_seconds": 180.0}
    assert report["pr_open_to_merge"]["queue_label"]["median_seconds"] == 60
    assert report["invalid_delivery_timestamps"] == 1
    assert "not commit-to-merge" in f.human(report)
