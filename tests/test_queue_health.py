"""Serial integration queue health line for fleet/board (#3356)."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import queue_health as q

NOW = datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)


def row(mins, n=1, pr=True, labels=("sc-integration-ready",)):
    out = {"number": n, "created_at": (NOW - timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "labels": [{"name": x} for x in labels]}
    if pr:
        out["pull_request"] = {}
    return out


def test_summary_counts_only_labelled_prs_and_ages_the_oldest():
    s = q.summarize([row(5, 1), row(20, 2), row(1, 3, pr=False), row(99, 4, labels=("x",))], NOW)
    assert s.count == 2 and round(s.oldest_minutes) == 20 and s.stalled


def test_warning_only_past_threshold():
    assert q.lines(q.summarize([row(14)], NOW), None) == ["integration queue: 1 ready PR, oldest 14 min"]
    out = q.lines(q.summarize([row(16)], NOW), "standing down: load 40")
    assert out[0].startswith("integration queue: 1 ready PR, oldest 16 min")
    assert any(line.startswith("WARNING") and "15 min" in line for line in out)
    assert out[-1] == "  coordinator: standing down: load 40"


def test_empty_queue_and_unreadable_rows():
    assert q.lines(q.summarize([], NOW), None) == ["integration queue: empty"]
    s = q.summarize([{"labels": [{"name": "sc-integration-ready"}], "pull_request": {}, "created_at": "junk"}], NOW)
    assert s.count == 1 and s.oldest_minutes is None and not s.stalled


def test_coordinator_reason_is_best_effort(monkeypatch):
    monkeypatch.setattr(q.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "Dec 04 x unit[1]: standing down for load\n", ""))
    assert q.coordinator_reason() == "standing down for load"
    monkeypatch.setattr(q.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert q.coordinator_reason() is None
    monkeypatch.setattr(q.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "no unit"))
    assert q.coordinator_reason() is None


def test_report_never_raises(monkeypatch):
    assert q.report(lambda path: (_ for _ in ()).throw(RuntimeError("api down")), NOW)[0].startswith("integration queue: unavailable")


def test_conflict_memo_lists_prs_waiting_on_an_owner_rebase_oldest_first(tmp_path):
    memo = tmp_path / "sc-integration-conflicts.json"
    since = int((NOW - timedelta(minutes=192)).timestamp())
    memo.write_text(json.dumps({
        "3387": {"head": "b" * 40, "since": since + 600, "paths": ["docs/GTK_RETIREMENT.md"]},
        "3379": {"head": "a" * 40, "since": since, "blobs": {"fakecast/receiver.py": "c" * 40}},
        "junk": {"head": "x"}, "5": "not a dict"}))
    out = q.conflict_lines(NOW, memo)
    assert out == [
        f"  waiting on owner rebase: #3379 since 02:48Z (3h 12m) at {'a' * 12}: fakecast/receiver.py",
        f"  waiting on owner rebase: #3387 since 02:58Z (3h 02m) at {'b' * 12}: docs/GTK_RETIREMENT.md"]
    assert q.conflict_lines(NOW, tmp_path / "missing.json") == []
    memo.write_text("{broken")
    assert q.conflict_lines(NOW, memo) == []


def test_report_filters_conflict_memo_against_one_current_pull_snapshot(monkeypatch, tmp_path):
    memo = tmp_path / "m.json"
    memo.write_text(json.dumps({str(n): {"head": head, "since": int(NOW.timestamp()), "paths": [f"{n}.py"]}
                                for n, head in ((7, "a" * 40), (8, "b" * 40),
                                                (9, "c" * 40), (10, "d" * 40))}))

    def pr(n, head, *, draft=False, labels=(q.LABEL,)):
        return {**row(n, n, labels=labels), "draft": draft,
                "head": {"sha": head, "ref": f"sc/issue-{n}-work",
                         "repo": {"full_name": "gmanldn/smoothcast"}},
                "base": {"ref": "develop"}}

    current = [pr(8, "e" * 40), pr(9, "c" * 40, draft=True), pr(10, "d" * 40)]
    calls = []

    def fetch(path):
        calls.append(path)
        if "/issues?" in path:
            return []
        if "/pulls?" in path:
            return current
        raise AssertionError(path)

    monkeypatch.setattr(q, "_memo_path", lambda: memo)
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)
    out = q.report(fetch, NOW)
    conflicts = [line for line in out if line.startswith("  waiting on owner rebase:")]
    assert len(conflicts) == 1 and "#10" in conflicts[0]
    assert any("#8" in line and "head changed since last block" in line for line in out)
    assert any("#9" in line and "draft" in line for line in out)
    assert not any("#7" in line for line in out)
    assert sum("/pulls?state=open" in path for path in calls) == 1


def test_report_does_not_claim_conflicts_when_open_pull_inventory_is_unavailable(monkeypatch, tmp_path):
    memo = tmp_path / "m.json"
    memo.write_text(json.dumps({"7": {"head": "a" * 40, "since": int(NOW.timestamp()), "paths": ["a.py"]}}))
    monkeypatch.setattr(q, "_memo_path", lambda: memo)
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)

    def fetch(path):
        return [] if "/issues?" in path else None

    out = q.report(fetch, NOW)
    assert not any("waiting on owner rebase" in line for line in out)
    assert any("PR recovery inventory: unavailable" in line for line in out)


def test_all_open_ticket_prs_classified_without_stale_conflict(tmp_path):
    memo = tmp_path / "memo.json"
    memo.write_text(json.dumps({"7": {"head": "a" * 40}, "8": {"head": "b" * 40}}))
    def pr(n, head, draft=False, labels=(), repo="gmanldn/smoothcast"):
        return {**row(n, n, labels=labels), "draft": draft,
                "head": {"sha": head, "ref": f"sc/issue-{n}-work", "repo": {"full_name": repo}},
                "base": {"ref": "develop"}}
    rows = [pr(7, "a" * 40, labels=(q.LABEL,)), pr(8, "c" * 40, labels=(q.LABEL,)),
            pr(9, "d" * 40, draft=True, labels=(q.LABEL,)), pr(10, "e" * 40),
            pr(11, "f" * 40, repo="someone/fork")]
    out = q.recovery_lines(lambda _: rows, NOW, memo)
    assert len(out) == 5
    assert "#10" in out[1] and "not queued" in out[1]
    assert "#9" in out[2] and "draft" in out[2]
    assert "#8" in out[3] and "queued" in out[3] and "conflict" not in out[3]
    assert "#7" in out[4] and "conflict" in out[4] and "a" * 12 in out[4]


def test_recovery_inventory_reports_incomplete_data(tmp_path):
    assert "unavailable" in q.recovery_lines(lambda _: None, NOW, tmp_path / "missing")[0]
    out = q.recovery_lines(lambda _: [None] * 100, NOW, tmp_path / "missing", max_pages=1)
    assert "incomplete" in out[0]


def test_recovery_inventory_canonical_branches_and_malformed_rows(tmp_path):
    def pr(n, branch):
        return {**row(n, n), "draft": False,
                "head": {"sha": "a" * 40, "ref": branch,
                         "repo": {"full_name": "gmanldn/smoothcast"}},
                "base": {"ref": "develop"}}
    rows = [
        pr(7, "sc/issue-7-fix"), pr(123, "sc/issue-123-good_slug.v2"),
        pr(0, "sc/issue-7-fix"),
        {**pr(8, "sc/issue-08-leading-zero"), "labels": []},
        {**pr(9, "sc/issue-9-invalid/slash"), "labels": []},
        {**pr(10, "sc/issue-10-"), "labels": []},
        {**pr(11, "sc/issue-11-fix"), "head": "bad"},
        {**pr(12, "sc/issue-12-fix"), "base": []},
        {**pr(13, "sc/issue-13-fix"), "head": {"repo": {"full_name": 123}}},
        {**pr(14, "sc/issue-14-fix"), "labels": 17},
    ]
    out = q.recovery_lines(lambda _: rows, NOW, tmp_path / "missing")
    assert out[0] == "PR recovery inventory: 2 open ticket PRs (oldest first)"
    assert "#123 " in out[1] and "#7 " in out[2]


def test_inventory_marks_stale_conflict_memo_as_changed_head(tmp_path):
    memo = tmp_path / "memo.json"
    memo.write_text(json.dumps({"8": {"head": "b" * 40}}))
    pr = {**row(8, 8, labels=(q.LABEL,)), "draft": False,
          "head": {"sha": "c" * 40, "ref": "sc/issue-8-work", "repo": {"full_name": "gmanldn/smoothcast"}},
          "base": {"ref": "develop"}}
    out = q.recovery_lines(lambda _: [pr], NOW, memo)
    assert "head changed since last block" in out[1] and "owner recovery" not in out[1]
    memo.write_text(json.dumps({"8": {"head": "c" * 40}}))
    assert "exact-head conflict" in q.recovery_lines(lambda _: [pr], NOW, memo)[1]


def test_invalid_labelled_branches_are_visible_and_escalated(tmp_path):
    def pr(n, age, branch, labels=(q.LABEL,), repo="gmanldn/smoothcast"):
        return {**row(age, n, labels=labels), "draft": False,
                "head": {"sha": "a" * 40, "ref": branch, "repo": {"full_name": repo}},
                "base": {"ref": "develop"}}

    rows = [pr(1, 9, "agent/1-fix"), pr(2, 10, "agent/2-fix"),
            pr(3, 30, "agent/3-fix"), pr(4, 1, "sc/issue-4-valid"),
            pr(5, 40, "release/other", labels=()),
            pr(6, 40, "agent/6-fix", repo="some/fork")]
    out = q.recovery_lines(lambda _: rows, NOW, tmp_path / "missing")
    assert out[0] == "PR recovery inventory: 4 open ticket PRs (oldest first)"
    assert "#3 " in out[1] and "ESCALATE" in out[1] and "invalid ticket branch" in out[1]
    assert "#2 " in out[2] and "INVESTIGATE" in out[2] and "invalid ticket branch" in out[2]
    assert "#1 " in out[3] and "invalid ticket branch" in out[3]
    assert "INVESTIGATE" not in out[3] and "ESCALATE" not in out[3]
    assert "same source SHA" in out[1]
    assert "#4 " in out[4] and "queued" in out[4]


def test_latency_percentiles_use_only_merged_integration_prs_and_one_bounded_read():
    def done(mins, merged=True, labels=(q.LABEL,)):
        r = row(mins + 10, labels=labels)
        r["merged_at"] = (NOW - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ") if merged else None
        return r
    rows = [done(m) for m in range(1, 21)] + [done(999, merged=False), done(999, labels=("x",)), "junk"]
    calls = []
    out = q.latency_lines(lambda p: calls.append(p) or rows, NOW)
    assert len(calls) == 1 and "state=closed" in calls[0] and "per_page=100" in calls[0]
    assert out == ["integration latency (create to merge, last 20 integrated of 23 closed PRs): "
                   "p50 10 min, p95 19 min, max 20 min"]
    assert q.latency_lines(lambda _: [], NOW) == ["integration latency: no recent integrated PRs"]
    assert q.latency_lines(lambda _: None, NOW) == ["integration latency: unavailable"]
    assert "unavailable (RuntimeError)" in q.latency_lines(lambda _: (_ for _ in ()).throw(RuntimeError()), NOW)[0]


def test_report_breaks_blocked_age_down_by_reason_separately_from_latency(monkeypatch, tmp_path):
    def pr(n, age, *, draft=False, labels=(q.LABEL,)):
        return {**row(age, n, labels=labels), "draft": draft,
                "head": {"sha": "a" * 40, "ref": f"sc/issue-{n}-w", "repo": {"full_name": "gmanldn/smoothcast"}},
                "base": {"ref": "develop"}}
    open_rows = [pr(1, 5, draft=True), pr(2, 50, draft=True), pr(3, 7), pr(4, 3), pr(5, 9, labels=())]
    merged = {**row(40, 6), "merged_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def fetch(path):
        if "/issues?" in path:
            return []
        return [merged] if "state=closed" in path else open_rows

    monkeypatch.setattr(q, "_memo_path", lambda: tmp_path / "none.json")
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)
    out = q.report(fetch, NOW)
    assert "blocked age by reason (open PRs, since creation):" in out
    assert "  2 x draft; review blocker before admission: max 50 min" in out
    assert "  2 x queued; coordinator outcome not established: max 7 min" in out
    assert "  1 x not queued; review handoff (missing sc-integration-ready): max 9 min" in out
    assert any(line.startswith("integration latency") and "max 40 min" in line for line in out)


def test_main_prints_the_report_instead_of_nothing():
    printed = []
    assert q.main(lambda path: [], printed.append) == 0
    assert printed and "integration queue: empty" in printed[0]


def test_missing_handoff_and_conflict_escalate_without_misclassifying_draft(tmp_path):
    memo = tmp_path / "memo.json"
    memo.write_text(json.dumps({"5": {"head": "a" * 40}}))

    def pr(n, age, labels=(), draft=False):
        return {**row(age, n, labels=labels), "draft": draft,
                "head": {"sha": "a" * 40, "ref": f"sc/issue-{n}-work",
                         "repo": {"full_name": "gmanldn/smoothcast"}},
                "base": {"ref": "develop"}}

    rows = [pr(1, 9), pr(2, 10), pr(3, 30), pr(4, 45, draft=True),
            pr(5, 31, labels=(q.LABEL,)), pr(6, 45, labels=(q.LABEL,))]
    lines = q.recovery_lines(lambda _: rows, NOW, memo)
    by_number = {int(line.split("#", 1)[1].split()[0]): line for line in lines[1:]}
    assert "missing sc-integration-ready" in by_number[1] and "INVESTIGATE" not in by_number[1]
    assert "INVESTIGATE" in by_number[2] and "missing sc-integration-ready" in by_number[2]
    assert "ESCALATE" in by_number[3] and "missing sc-integration-ready" in by_number[3]
    assert "ESCALATE" not in by_number[4] and "draft" in by_number[4]
    assert "ESCALATE" in by_number[5] and "exact-head conflict" in by_number[5]
    assert "ESCALATE" in by_number[6] and "queued; coordinator outcome not established" in by_number[6]


def test_partial_inventory_failure_preserves_ready_summary_and_latency(monkeypatch, tmp_path):
    monkeypatch.setattr(q, "_memo_path", lambda: tmp_path / "missing")
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)
    def fetch(path):
        if "/issues?" in path:
            return [row(1)]
        if "state=open" in path:
            raise RuntimeError("PR API unavailable")
        return []
    out = q.report(fetch, NOW)
    assert out[0] == "integration queue: 1 ready PR, oldest 1 min"
    assert "PR recovery inventory: unavailable (RuntimeError)" in out
    assert "integration latency: no recent integrated PRs" in out


def test_draft_with_matching_conflict_memo_stays_draft_and_never_routes_to_recovery(tmp_path):
    """Authority fence (#5403): a draft is a review blocker even when its head matches a memo."""
    memo = tmp_path / "memo.json"
    memo.write_text(json.dumps({"9": {"head": "d" * 40}}))
    pr = {**row(45, 9, labels=(q.LABEL,)), "draft": True,
          "head": {"sha": "d" * 40, "ref": "sc/issue-9-work", "repo": {"full_name": "gmanldn/smoothcast"}},
          "base": {"ref": "develop"}}
    inventory, conflicts, _blocked = q._recovery_snapshot(lambda _: [pr], NOW, memo)
    assert "draft; review blocker" in inventory[1]
    assert "exact-head conflict" not in inventory[1]
    assert not any("#9" in line for line in conflicts)


def test_ready_unknown_outcomes_and_changed_heads_escalate_by_pr_age(tmp_path):
    memo = tmp_path / "memo.json"
    memo.write_text(json.dumps({"4": {"head": "b" * 40}}))

    def pr(n, age):
        return {**row(age, n), "draft": False,
                "head": {"sha": "a" * 40, "ref": f"sc/issue-{n}-work",
                         "repo": {"full_name": "gmanldn/smoothcast"}},
                "base": {"ref": "develop"}}

    inventory, conflicts, grouped = q._recovery_snapshot(
        lambda _: [pr(1, 9), pr(2, 10), pr(3, 30), pr(4, 40)], NOW, memo)
    by_number = {int(line.split("#", 1)[1].split()[0]): line for line in inventory[1:]}
    assert "INVESTIGATE" not in by_number[1] and "ESCALATE" not in by_number[1]
    assert "INVESTIGATE: queued; coordinator outcome not established" in by_number[2]
    assert "ESCALATE: queued; coordinator outcome not established" in by_number[3]
    assert "ESCALATE: queued; head changed since last block" in by_number[4]
    assert not conflicts  # An aged replacement head is not a confirmed conflict.
    assert "  3 x queued; coordinator outcome not established: max 30 min" in grouped


def test_duplicate_receipt_visible_only_for_exact_ready_head_and_base(tmp_path):
    memo = tmp_path / "conflicts.json"
    receipts = tmp_path / q.DUPLICATES_NAME
    head, base = "a" * 40, "b" * 40
    branch = "sc/issue-7-work"
    receipts.write_text(json.dumps({"7": {
        "branch": branch, "head": head, "base": base, "observed": 123}}))

    pr = {**row(45, 7), "draft": False, "auto_merge": None,
          "head": {"sha": head, "ref": branch, "repo": {"full_name": "gmanldn/smoothcast"}},
          "base": {"ref": "develop", "sha": base}}

    def status(payload):
        return q.recovery_lines(lambda _: [payload], NOW, memo)[1]

    assert "ESCALATE: exact-head/base duplicate proven" in status(pr)
    assert "duplicate proven" not in status({**pr, "head": {**pr["head"], "sha": "c" * 40}})
    assert "duplicate proven" not in status({**pr, "base": {**pr["base"], "sha": "c" * 40}})
    assert "duplicate proven" not in status({**pr, "base": {"ref": "develop"}})
    assert "duplicate proven" not in status({**pr, "draft": True})
    assert "duplicate proven" not in status({**pr, "auto_merge": {}})
    assert "duplicate proven" not in status({**pr, "labels": []})
    memo.write_text(json.dumps({"7": {"head": head, "paths": ["a.py"]}}))
    assert "exact-head conflict" in status(pr)
    memo.unlink()
    receipts.write_text("{bad")
    assert "duplicate proven" not in status(pr)
