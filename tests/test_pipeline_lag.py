"""Release-pipeline lag report: pure build over fakes, bounded gh use (#3766)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import pipeline_lag as pl

NOW = 1_800_000_000.0


def iso(mins_ago):
    import datetime
    return datetime.datetime.fromtimestamp(NOW - mins_ago * 60, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def data(**kw):
    base = {"test_ts": NOW - 90 * 60, "ahead": 7,
            "run": {"status": "completed", "conclusion": "success", "databaseId": 42,
                    "startedAt": iso(100), "updatedAt": iso(70), "createdAt": iso(101)},
            "promotions": [{"number": 5, "mergedAt": iso(60), "body": "- Integrated changes: 12\n- Evidence: https://x/actions/runs/42\n"},
                           {"number": 4, "mergedAt": iso(300), "body": "no count"}],
            "queue": [{"createdAt": iso(193)}, {"createdAt": iso(3)}],
            "deferrals": {"a": {"ts": NOW - 7200, "unverified": ["t.py"]}, "b": {"ts": NOW - 60}}}
    base.update(kw)
    return base


def test_report_full():
    r = pl.build_report(data(), NOW)
    assert round(r["test_age_min"]) == 90 and r["develop_ahead"] == 7
    assert r["last_qualify"]["promoted"] and round(r["last_qualify"]["duration_min"]) == 30
    assert [p["changes"] for p in r["promotions"]] == [12, None]
    assert r["queue"]["ready"] == 2 and r["queue"]["stalled"] and round(r["queue"]["oldest_min"]) == 193
    assert r["deferrals"]["pending"] == 2 and r["deferrals"]["unverified"] == 1
    assert round(r["deferrals"]["oldest_h"]) == 2
    line = pl.summary_line(r)
    assert "STALLED" in line and "develop +7" in line and "promoted" in line
    assert "UNVERIFIED" in "\n".join(pl.render(r))


def test_queue_not_stalled_at_threshold_and_unpromoted_run():
    r = pl.build_report(data(queue=[{"createdAt": iso(15)}], promotions=[]), NOW)
    assert not r["queue"]["stalled"] and not r["last_qualify"]["promoted"]


def test_missing_data_stays_unknown():
    r = pl.build_report({"unavailable": ["run"]}, NOW)
    assert r["last_qualify"] is None and r["test_age_min"] is None and r["develop_ahead"] is None
    assert r["queue"]["ready"] == 0 and r["deferrals"]["pending"] == 0
    assert "?" in pl.summary_line(r) and "unavailable" in "\n".join(pl.render(r))
    json.dumps(r)


def test_gh_facts_three_calls_and_failures_named():
    seen = []

    def fake(cmd):
        seen.append(cmd[:3])
        return None if "pr" in cmd and "merged" in cmd else json.dumps([{"number": 1}])

    f = pl.gh_facts(fake)
    assert len([c for c in seen if c[2] != "view"]) == 3 and f["unavailable"] == ["promotions"] and f["run"] == {"number": 1}


def test_gh_missing_is_offline_safe():
    f = pl.gh_facts(lambda _c: None)
    assert f["unavailable"] == ["run", "promotions", "queue"] and f["run"] is None


def test_gather_cache_skips_gh(tmp_path, monkeypatch):
    monkeypatch.setattr(pl, "_cache_path", lambda _r: tmp_path / "c.json")
    (tmp_path / "c.json").write_text(json.dumps({"at": NOW - 10, "gh": {
        "unavailable": [], "run": None, "promotions": [], "queue": []}}))
    monkeypatch.setattr(pl, "_run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("gh called")) if a[0][0] == "gh" else None)
    out = pl.gather(Path(tmp_path), now=NOW)
    assert out["queue"] == []


def test_last_qualify_skips_plan_only_ticks():
    """#3766: every develop push ticks the planner; the board reports the last real qualification."""
    tick = {"databaseId": 3, "status": "completed", "conclusion": "success",
            "startedAt": "2026-12-05T08:00:00Z", "updatedAt": "2026-12-05T08:01:00Z"}
    real = {"databaseId": 2, "status": "completed", "conclusion": "failure",
            "startedAt": "2026-12-05T03:30:00Z", "updatedAt": "2026-12-05T04:40:00Z"}
    assert pl.real_run([tick, dict(tick, databaseId=4), real]) == real
    assert pl.real_run([tick]) == tick and pl.real_run([]) is None
    f = pl.gh_facts(lambda cmd: json.dumps([tick, real]) if "run" in cmd else "[]")
    assert f["run"] == real


def test_queue_counts_only_actionable_prs_and_says_why():
    q = [{"createdAt": iso(300), "headRefName": "sc/ship-slots-3271"},
         {"createdAt": iso(200), "headRefName": "sc/issue-1-ab", "mergeStateStatus": "DIRTY"},
         {"createdAt": iso(100), "headRefName": "sc/issue-2-ab", "statusCheckRollup": [{"description": "preserved; not handed off"}]},
         {"createdAt": iso(4), "headRefName": "sc/issue-3-ab", "mergeStateStatus": "CLEAN"}]
    r = pl.build_report(data(queue=q), NOW)
    assert r["queue"]["ready"] == 1 and not r["queue"]["stalled"] and round(r["queue"]["oldest_min"]) == 4
    assert r["queue"]["skipped"] == {"branch not sc/issue-N-": 1, "conflicting": 1, "preserved": 1}
    text = "\n".join(pl.render(r))
    assert "skipped 3 not actionable" in text and "1 conflicting" in text


def job(name, started):
    return {"name": name, "startedAt": started, "conclusion": "success" if started.startswith("2026") else None}


def test_last_qualify_skips_never_started_and_plan_only_runs():
    zero = {"databaseId": 9, "status": "completed", "conclusion": "cancelled",
            "startedAt": "2026-12-05T09:00:00Z", "updatedAt": "2026-12-05T09:20:00Z"}
    plan = dict(zero, databaseId=8)
    real = dict(zero, databaseId=7, conclusion="success")
    jobs = {9: [], 8: [job("Plan", "2026-12-05T08:00:00Z"), job("lane", "0001-01-01T00:00:00Z")],
            7: [job("Plan", "2026-12-05T07:00:00Z"), job("lane unit", "2026-12-05T07:01:00Z")]}
    assert pl.real_run([zero, plan, real], lambda r: jobs[r["databaseId"]]) == real
    assert pl.real_run([zero, plan], lambda r: jobs[r["databaseId"]]) is None

    def fake(cmd):
        if cmd[2] == "view":
            return json.dumps({"jobs": jobs[int(cmd[3])]})
        return json.dumps([zero, plan, real]) if cmd[1] == "run" else "[]"

    f = pl.gh_facts(fake)
    assert f["run"] == real and f["newest_run"] == zero
    r = pl.build_report(data(run=f["run"], newest_run=f["newest_run"]), NOW)
    assert any(line.startswith("newest qualify run: cancelled") for line in pl.render(r))


def test_blocked_ages_remain_visible_with_young_actionable_pr():
    rows = [
        {"createdAt": iso(193), "headRefName": "sc/issue-1-work", "mergeable": "CONFLICTING"},
        {"createdAt": iso(75), "headRefName": "sc/issue-2-work",
         "statusCheckRollup": [{"description": "preserved"}]},
        {"createdAt": iso(4), "headRefName": "sc/issue-3-work"},
    ]
    report = pl.build_report(data(queue=rows), NOW)
    q = report["queue"]
    assert q["ready"] == 1 and not q["stalled"]
    assert q["total"] == 3 and q["oldest_all_min"] == 193
    assert q["oldest_skipped_min"] == 193
    assert q["oldest_by_reason_min"] == {"conflicting": 193, "preserved": 75}
    assert q["investigate"] == 2 and q["escalate"] == 2 and q["complete"]
    assert "oldest 3.2h" in pl.summary_line(report)
    assert "2 >=30m" in pl.summary_line(report)
    assert "conflicting: 3.2h" in "\n".join(pl.render(report))


def test_queue_age_boundaries_and_unknown_timestamps():
    rows = [{"createdAt": iso(m)} for m in (9, 10, 29, 30, -1)]
    rows += [{"createdAt": "junk"}, {}, {"createdAt": "2027-01-15T00:00:00"}]
    q = pl.build_report(data(queue=rows), NOW)["queue"]
    assert q["total"] == 8 and q["oldest_all_min"] == 30
    assert q["investigate"] == 3 and q["escalate"] == 1
    assert q["unknown_age"] == 4 and q["complete"]


def test_queue_listing_bound_and_base_scope_are_explicit():
    seen = []
    def fake(cmd):
        if "--label" in cmd:
            seen.append(cmd)
            return json.dumps([{"createdAt": iso(31)}] * 100)
        return "[]"

    facts = pl.gh_facts(fake)
    assert len(seen) == 1 and seen[0][seen[0].index("--base") + 1] == "develop"
    assert "queue pagination bound" in facts["unavailable"]
    report = pl.build_report(facts, NOW)
    assert report["queue"]["total"] == 100 and not report["queue"]["complete"]
    assert "partial" in pl.summary_line(report)
    assert "partial" in "\n".join(pl.render(report))


def test_unavailable_queue_is_not_a_confirmed_empty_queue():
    report = pl.build_report(data(queue=[], unavailable=["queue"]), NOW)
    assert not report["queue"]["complete"]
    assert "partial" in pl.summary_line(report)
    assert pl.build_report(data(queue=[]), NOW)["queue"]["complete"]


def test_bounded_partial_queue_reuses_existing_cache(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(pl, "_cache_path", lambda _r: path)
    monkeypatch.setattr(pl, "_run", lambda *a, **k: None)
    facts = {"run": None, "promotions": [], "queue": [{"createdAt": iso(31)}] * 100,
             "unavailable": ["queue pagination bound"]}
    monkeypatch.setattr(pl, "gh_facts", lambda _run: facts)
    assert pl.gather(tmp_path, now=NOW)["queue"] == facts["queue"]
    assert path.exists()
    monkeypatch.setattr(pl, "gh_facts", lambda _run: (_ for _ in ()).throw(AssertionError("refetched")))
    cached = pl.gather(tmp_path, now=NOW + 5)
    assert cached["unavailable"] == ["queue pagination bound", "git origin/test"]
    assert cached["queue"] == facts["queue"]
    assert cached["test_ts"] is None and cached["ahead"] is None
