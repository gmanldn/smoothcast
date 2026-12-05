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
    assert len(seen) == 3 and f["unavailable"] == ["promotions"] and f["run"] == {"number": 1}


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
