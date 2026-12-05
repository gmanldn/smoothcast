#!/usr/bin/env python3
"""Read-only release-pipeline lag report (#3766, umbrella #3697).

    python3 scripts/ci/pipeline_lag.py [--json]

Answers "where is delivery waiting?": age of the ``test`` tip, commits develop is
ahead of it, the last qualify run, changes promoted per recent cycle, the oldest
ready PR in the integration queue and pending certification deferrals. Pure
``build_report`` over injected data; the CLI gathers it from local git, the
batch-certify ledger and at most three ``gh`` calls, cached for 60 seconds.
Nothing is written to GitHub and no ship/queue state is touched.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch_certify as bc  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
QUEUE_STALL_MINUTES = 15  # same threshold as scripts/queue_health.py
CACHE_TTL = 60
CACHE_NAME = "sc-pipeline-lag-cache.json"
WORKFLOW = "qualify-test.yml"
CYCLES = 5
RUN_ROWS = 30  # every develop push ticks the planner (#3766); look past the no-op ticks
REAL_RUN_MINUTES = 5  # a no-op or cooldown tick plans and exits within a couple of minutes
_CHANGES = re.compile(r"Integrated changes:\s*(\d+)")


def _ts(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _minutes(now: float, then: float | None) -> float | None:
    return None if then is None else max(0.0, (now - then) / 60)


def build_report(data: dict, now: float) -> dict:
    """Pure: injected facts in, report out. Missing facts stay None, never guessed.

    *data* keys: test_ts, develop_ts (epoch), ahead (int), run (gh run row),
    promotions (merged promote PR rows), queue (open ready PR rows),
    deferrals (batch-certify ledger entries).
    """
    run = data.get("run") or None
    promos = [p for p in data.get("promotions") or [] if isinstance(p, dict)]
    out: dict = {
        "test_age_min": _minutes(now, data.get("test_ts")),
        "develop_ahead": data.get("ahead"),
        "last_qualify": None,
        "promotions": [],
        "queue": {"ready": 0, "oldest_min": None, "stalled": False},
        "deferrals": {"pending": 0, "unverified": 0, "oldest_h": None},
        "unavailable": sorted(data.get("unavailable") or []),
    }
    if run:
        start, end = _ts(run.get("startedAt") or run.get("createdAt")), _ts(run.get("updatedAt"))
        run_id = str(run.get("databaseId") or "")
        done = run.get("status") == "completed"
        out["last_qualify"] = {
            "status": run.get("status"), "conclusion": run.get("conclusion") or None,
            "duration_min": _minutes(end, start) if done and start and end else None,
            "age_min": _minutes(now, end if done else start),
            "promoted": bool(run_id and any(f"/runs/{run_id}" in str(p.get("body") or "") for p in promos)),
        }
    for p in sorted(promos, key=lambda p: str(p.get("mergedAt") or ""), reverse=True)[:CYCLES]:
        m = _CHANGES.search(str(p.get("body") or ""))
        out["promotions"].append({"pr": p.get("number"), "merged_age_min": _minutes(now, _ts(p.get("mergedAt"))),
                                  "changes": int(m.group(1)) if m else None})
    ages = [a for a in (_minutes(now, _ts(r.get("createdAt"))) for r in data.get("queue") or []
                        if isinstance(r, dict)) if a is not None]
    ready = len(data.get("queue") or [])
    oldest = max(ages) if ages else None
    out["queue"] = {"ready": ready, "oldest_min": oldest,
                    "stalled": oldest is not None and oldest > QUEUE_STALL_MINUTES}
    pend = [v for v in (data.get("deferrals") or {}).values() if isinstance(v, dict)]
    out["deferrals"] = {
        "pending": len(pend), "unverified": sum(1 for v in pend if v.get("unverified")),
        "oldest_h": max(0.0, (now - min(v.get("ts", now) for v in pend)) / 3600) if pend else None}
    return out


def _fmt(minutes: float | None) -> str:
    if minutes is None:
        return "?"
    return f"{minutes:.0f}m" if minutes < 120 else f"{minutes / 60:.1f}h"


def summary_line(r: dict) -> str:
    """One board line: where delivery is waiting."""
    q, d, lq = r["queue"], r["deferrals"], r["last_qualify"]
    ahead = "?" if r["develop_ahead"] is None else r["develop_ahead"]
    qual = "no run" if not lq else (
        f"{lq['conclusion'] or lq['status']}{', promoted' if lq['promoted'] else ''}, {_fmt(lq['duration_min'])}")
    flag = " STALLED" if q["stalled"] else ""
    return (f"pipeline lag: test {_fmt(r['test_age_min'])} old, develop +{ahead}; qualify {qual}; "
            f"queue {q['ready']} oldest {_fmt(q['oldest_min'])}{flag}; "
            f"deferrals {d['pending']} ({d['unverified']} UNVERIFIED)")


def render(r: dict) -> list[str]:
    q, d, lq = r["queue"], r["deferrals"], r["last_qualify"]
    lines = [f"test tip age: {_fmt(r['test_age_min'])}; develop ahead of test by "
             f"{'?' if r['develop_ahead'] is None else r['develop_ahead']} commit(s)"]
    if lq:
        lines.append(f"last qualify: {lq['conclusion'] or lq['status']}, duration {_fmt(lq['duration_min'])}, "
                     f"{_fmt(lq['age_min'])} ago, promoted: {'yes' if lq['promoted'] else 'no'}")
    else:
        lines.append("last qualify: unknown")
    if r["promotions"]:
        lines.append("promotions (newest first): " + ", ".join(
            f"#{p['pr']} {p['changes'] if p['changes'] is not None else '?'} change(s) {_fmt(p['merged_age_min'])} ago"
            for p in r["promotions"]))
    else:
        lines.append("promotions: none found")
    lines.append(f"integration queue: {q['ready']} ready, oldest {_fmt(q['oldest_min'])}"
                 + (f"; over {QUEUE_STALL_MINUTES} min: coordinator may be stalled" if q["stalled"] else ""))
    oldest_h = "?" if d["oldest_h"] is None else "%.1fh" % d["oldest_h"]
    lines.append(f"certification deferrals: {d['pending']} pending, {d['unverified']} ship-UNVERIFIED, "
                 f"oldest {oldest_h}")
    if r["unavailable"]:
        lines.append("unavailable (gh/git): " + ", ".join(r["unavailable"]))
    return lines


# ---------------------------------------------------------------- gathering
def _run(args: list[str], cwd: Path = ROOT, timeout: int = 20) -> str | None:
    try:
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def _cache_path(root: Path) -> Path | None:
    out = _run(["git", "rev-parse", "--git-common-dir"], root, 5)
    return (root / out.strip()).resolve() / CACHE_NAME if out and out.strip() else None


def real_run(rows: list) -> dict | None:
    """Newest qualification that really ran its lanes, not a plan-only tick (#3766).

    A tick is short; a qualification runs far longer. A run still in progress or
    without timestamps is kept only when nothing longer is known (never guessed green).
    """
    rows = [r for r in rows if isinstance(r, dict)]
    for row in rows:
        start, end = _ts(row.get("startedAt") or row.get("createdAt")), _ts(row.get("updatedAt"))
        if start is not None and end is not None and (end - start) / 60 >= REAL_RUN_MINUTES:
            return row
    return rows[0] if rows else None


def gh_facts(run: Callable[[list[str]], str | None] = _run) -> dict:
    """At most three read-only gh calls. A failed call is named in ``unavailable``."""
    calls = {
        "run": ["gh", "run", "list", "--workflow", WORKFLOW, "--limit", str(RUN_ROWS), "--json",
                "status,conclusion,databaseId,createdAt,startedAt,updatedAt"],
        "promotions": ["gh", "pr", "list", "--state", "merged", "--search", "head:promote/test-",
                       "--limit", str(CYCLES), "--json", "number,body,mergedAt"],
        "queue": ["gh", "pr", "list", "--state", "open", "--label", "sc-integration-ready", "--limit", "100",
                  "--json", "number,createdAt"],
    }
    facts: dict = {"unavailable": []}
    for key, cmd in calls.items():
        raw = run(cmd)
        try:
            val = json.loads(raw) if raw else None
        except ValueError:
            val = None
        if val is None:
            facts["unavailable"].append(key)
            val = [] if key != "run" else None
        facts[key] = (real_run(val) if isinstance(val, list) else None) if key == "run" else val
    return facts


def gather(root: Path = ROOT, now: float | None = None, run: Callable[[list[str]], str | None] | None = None) -> dict:
    now = time.time() if now is None else now
    cache = _cache_path(root)
    gh: dict | None = None
    if cache and run is None:
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            if 0 <= now - saved["at"] < CACHE_TTL:
                gh = saved["gh"]
        except (OSError, ValueError, KeyError, TypeError):
            gh = None
    if gh is None:
        gh = gh_facts(run or _run)
        if cache and run is None and not gh["unavailable"]:
            try:
                cache.write_text(json.dumps({"at": now, "gh": gh}), encoding="utf-8")
            except OSError:
                pass

    def git(*a: str) -> str | None:
        out = _run(["git", *a], root, 10)
        return out.strip() if out else None

    unavailable = list(gh["unavailable"])
    test_ts = git("log", "-1", "--format=%ct", "origin/test")
    ahead = git("rev-list", "--count", "origin/test..origin/develop")
    if test_ts is None or ahead is None:
        unavailable.append("git origin/test")
    return {"test_ts": float(test_ts) if test_ts else None, "ahead": int(ahead) if ahead else None,
            "run": gh["run"], "promotions": gh["promotions"], "queue": gh["queue"],
            "deferrals": bc.pending_deferrals(bc.ledger_path(root)), "unavailable": unavailable}


def board_line(root: Path = ROOT) -> str:
    """Never raises: the board must stay readable."""
    try:
        return summary_line(build_report(gather(root), time.time()))
    except Exception as exc:  # noqa: BLE001 - telemetry must not break the board
        return f"pipeline lag: unavailable ({type(exc).__name__})"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)
    if _run(["gh", "--version"], ROOT, 5) is None:
        print("gh is unavailable: showing local git and ledger data only; GitHub-backed rows read '?'.",
              file=sys.stderr)
        facts = gather(ROOT, run=lambda _cmd: None)
    else:
        facts = gather(ROOT)
    report = build_report(facts, time.time())
    print(json.dumps(report, indent=1, sort_keys=True) if args.json else "\n".join(render(report)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
