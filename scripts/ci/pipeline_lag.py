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
QUEUE_LIMIT = 100
INVESTIGATE_MINUTES = 10
ESCALATE_MINUTES = 30
CACHE_TTL = 60
CACHE_NAME = "sc-pipeline-lag-cache.json"
WORKFLOW = "qualify-test.yml"
CYCLES = 5
RUN_ROWS = 30  # every develop push ticks the planner (#3766); look past the no-op ticks
REAL_RUN_MINUTES = 5  # a no-op or cooldown tick plans and exits within a couple of minutes
_CHANGES = re.compile(r"Integrated changes:\s*(\d+)")
COORDINATOR_BRANCH = re.compile(r"^sc/issue-\d+-")  # the integration coordinator only acts on these
JOB_LOOKUPS = 5  # newest runs whose jobs are inspected to find the last one that started lanes
_PLAN_JOB = re.compile(r"plan", re.I)


def _ts(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _minutes(now: float, then: float | None) -> float | None:
    return None if then is None else max(0.0, (now - then) / 60)


def _queue_age(row: dict, now: float) -> float | None:
    """Unknown or future creation dates are not evidence of a fresh PR."""
    try:
        made = datetime.fromisoformat(str(row.get("createdAt")).replace("Z", "+00:00"))
        if made.utcoffset() is None:
            return None
        stamp = made.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return (now - stamp) / 60 if stamp <= now else None


def unactionable(row: dict) -> str | None:
    """Why the integration coordinator cannot act on this ready PR, or None (unknown fields stay actionable)."""
    branch = row.get("headRefName")
    if branch is not None and not COORDINATOR_BRANCH.match(str(branch)):
        return "branch not sc/issue-N-"
    if row.get("mergeStateStatus") == "DIRTY" or row.get("mergeable") == "CONFLICTING":
        return "conflicting"
    if any("preserved" in json.dumps(c).lower() for c in row.get("statusCheckRollup") or []):
        return "preserved"
    return None


def build_report(data: dict, now: float) -> dict:
    """Pure: injected facts in, report out. Missing facts stay None, never guessed.

    *data* keys: test_ts, develop_ts (epoch), ahead (int), run (gh run row),
    promotions (merged promote PR rows), queue (open ready PR rows),
    deferrals (batch-certify ledger entries).
    """
    run = data.get("run") or None
    promos = [p for p in data.get("promotions") or [] if isinstance(p, dict)]
    newest = data.get("newest_run") or None
    out: dict = {
        "newest_run": None,
        "test_age_min": _minutes(now, data.get("test_ts")),
        "develop_ahead": data.get("ahead"),
        "last_qualify": None,
        "promotions": [],
        "queue": {"ready": 0, "oldest_min": None, "stalled": False, "skipped": {}},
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
    if newest:
        n_end = _ts(newest.get("updatedAt"))
        n_done = newest.get("status") == "completed"
        out["newest_run"] = {"status": newest.get("status"), "conclusion": newest.get("conclusion") or None,
                             "age_min": _minutes(now, n_end if n_done else _ts(newest.get("startedAt") or newest.get("createdAt")))}
    for p in sorted(promos, key=lambda p: str(p.get("mergedAt") or ""), reverse=True)[:CYCLES]:
        m = _CHANGES.search(str(p.get("body") or ""))
        out["promotions"].append({"pr": p.get("number"), "merged_age_min": _minutes(now, _ts(p.get("mergedAt"))),
                                  "changes": int(m.group(1)) if m else None})
    raw_queue = data.get("queue")
    rows = [r for r in raw_queue if isinstance(r, dict)] if isinstance(raw_queue, list) else []
    skipped: dict[str, int] = {}
    oldest_by_reason: dict[str, float | None] = {}
    live_count = 0
    live_ages, blocked_ages, all_ages = [], [], []
    for row in rows:
        age = _queue_age(row, now)
        why = unactionable(row)
        if age is not None:
            all_ages.append(age)
        if why:
            skipped[why] = skipped.get(why, 0) + 1
            prior = oldest_by_reason.setdefault(why, None)
            if age is not None:
                blocked_ages.append(age)
                oldest_by_reason[why] = age if prior is None else max(age, prior)
        else:
            live_count += 1
            if age is not None:
                live_ages.append(age)
    oldest = max(live_ages, default=None)
    complete = (isinstance(raw_queue, list) and len(rows) == len(raw_queue) < QUEUE_LIMIT
                and not any(str(key).startswith("queue") for key in out["unavailable"]))
    out["queue"] = {
        "ready": live_count, "oldest_min": oldest, "skipped": skipped,
        "stalled": oldest is not None and oldest > QUEUE_STALL_MINUTES,
        "total": len(rows), "oldest_all_min": max(all_ages, default=None),
        "oldest_skipped_min": max(blocked_ages, default=None),
        "oldest_by_reason_min": oldest_by_reason,
        "investigate": sum(a >= INVESTIGATE_MINUTES for a in all_ages),
        "escalate": sum(a >= ESCALATE_MINUTES for a in all_ages),
        "unknown_age": len(rows) - len(all_ages), "complete": complete,
    }
    pend = [v for v in (data.get("deferrals") or {}).values() if isinstance(v, dict)]
    out["deferrals"] = {
        "pending": len(pend), "unverified": sum(1 for v in pend if v.get("unverified")),
        "oldest_h": max(0.0, (now - min(v.get("ts", now) for v in pend)) / 3600) if pend else None}
    return out


def _fmt(minutes: float | None) -> str:
    if minutes is None:
        return "?"
    return f"{minutes:.0f}m" if minutes < 120 else f"{minutes / 60:.1f}h"


def _queue_age_line(q: dict) -> str:
    partial = " (partial)" if not q["complete"] else ""
    return (f"observed {q['total']} PRs{partial}, oldest {_fmt(q['oldest_all_min'])}; "
            f"{q['investigate']} >={INVESTIGATE_MINUTES}m, "
            f"{q['escalate']} >={ESCALATE_MINUTES}m; {q['unknown_age']} unknown age")


def summary_line(r: dict) -> str:
    """One board line: where delivery is waiting."""
    q, d, lq = r["queue"], r["deferrals"], r["last_qualify"]
    ahead = "?" if r["develop_ahead"] is None else r["develop_ahead"]
    qual = "no run" if not lq else (
        f"{lq['conclusion'] or lq['status']}{', promoted' if lq['promoted'] else ''}, {_fmt(lq['duration_min'])}")
    flag = " STALLED" if q["stalled"] else ""
    return (f"pipeline lag: test {_fmt(r['test_age_min'])} old, develop +{ahead}; qualify {qual}; "
            f"queue {q['ready']} oldest {_fmt(q['oldest_min'])}{flag}; "
            f"{_queue_age_line(q)}; deferrals {d['pending']} ({d['unverified']} UNVERIFIED)")


def render(r: dict) -> list[str]:
    q, d, lq = r["queue"], r["deferrals"], r["last_qualify"]
    lines = [f"test tip age: {_fmt(r['test_age_min'])}; develop ahead of test by "
             f"{'?' if r['develop_ahead'] is None else r['develop_ahead']} commit(s)"]
    nr = r.get("newest_run")
    if lq:
        lines.append(f"last qualify (started lane jobs): {lq['conclusion'] or lq['status']}, duration {_fmt(lq['duration_min'])}, "
                     f"{_fmt(lq['age_min'])} ago, promoted: {'yes' if lq['promoted'] else 'no'}")
    else:
        lines.append("last qualify: unknown")
    if nr:
        lines.append(f"newest qualify run: {nr['conclusion'] or nr['status']}, {_fmt(nr['age_min'])} ago")
    if r["promotions"]:
        lines.append("promotions (newest first): " + ", ".join(
            f"#{p['pr']} {p['changes'] if p['changes'] is not None else '?'} change(s) {_fmt(p['merged_age_min'])} ago"
            for p in r["promotions"]))
    else:
        lines.append("promotions: none found")
    skipped = q.get("skipped") or {}
    lines.append(f"integration queue: {q['ready']} ready, oldest {_fmt(q['oldest_min'])}"
                 + (f"; skipped {sum(skipped.values())} not actionable ("
                    + ", ".join(f"{n} {why}" for why, n in sorted(skipped.items())) + ")" if skipped else "")
                 + (f"; over {QUEUE_STALL_MINUTES} min: coordinator may be stalled" if q["stalled"] else ""))
    lines.append(_queue_age_line(q))
    if skipped:
        reasons = ", ".join(f"{why}: {_fmt(age)}"
                            for why, age in sorted(q["oldest_by_reason_min"].items()))
        lines.append(f"oldest skipped: {_fmt(q['oldest_skipped_min'])}; "
                     f"advisory oldest by reason: {reasons}")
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


def lanes_started(jobs: Any) -> bool | None:
    """True when a non-plan job really began; False for zero-job or plan-only runs; None when unknown."""
    if not isinstance(jobs, list):
        return None
    for job in jobs:
        if isinstance(job, dict) and not _PLAN_JOB.search(str(job.get("name") or "")) \
                and (_ts(job.get("startedAt")) or 0) > 0 and job.get("conclusion") != "skipped":
            return True
    return False


def real_run(rows: list, jobs_for: Callable[[dict], Any] | None = None) -> dict | None:
    """Newest qualification that really ran its lanes, not a plan-only tick or a never-started run.

    With *jobs_for* (row -> gh jobs list, or None if unavailable) the first run that started a
    non-plan job wins; runs with zero jobs (coalesced/cancelled before starting) and plan-only
    runs are skipped. Without job facts a tick is told from a qualification by duration; a run
    still in progress or without timestamps is kept only when nothing better is known.
    """
    rows = [r for r in rows if isinstance(r, dict)]
    unknown = None
    for i, row in enumerate(rows):
        started = lanes_started(jobs_for(row)) if jobs_for and i < JOB_LOOKUPS else None
        if started is True:
            return row
        if started is False:
            continue
        start, end = _ts(row.get("startedAt") or row.get("createdAt")), _ts(row.get("updatedAt"))
        if start is not None and end is not None and (end - start) / 60 >= REAL_RUN_MINUTES:
            return row
        unknown = unknown or row
    return unknown if jobs_for or not rows else rows[0]


def gh_facts(run: Callable[[list[str]], str | None] = _run) -> dict:
    """Three read-only gh listings plus up to five cheap job lookups. A failed call is named in ``unavailable``."""
    calls = {
        "run": ["gh", "run", "list", "--workflow", WORKFLOW, "--limit", str(RUN_ROWS), "--json",
                "status,conclusion,databaseId,createdAt,startedAt,updatedAt"],
        "promotions": ["gh", "pr", "list", "--state", "merged", "--search", "head:promote/test-",
                       "--limit", str(CYCLES), "--json", "number,body,mergedAt"],
        "queue": ["gh", "pr", "list", "--state", "open", "--base", "develop",
                  "--label", "sc-integration-ready", "--limit", str(QUEUE_LIMIT),
                  "--json", "number,createdAt,headRefName,mergeStateStatus,mergeable,statusCheckRollup"],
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
        if key == "run":
            rows = val if isinstance(val, list) else []
            facts["newest_run"] = next((r for r in rows if isinstance(r, dict)), None)

            def jobs_for(row: dict) -> Any:
                try:
                    return json.loads(run(["gh", "run", "view", str(row.get("databaseId")), "--json", "jobs"]) or "")["jobs"]
                except (ValueError, KeyError, TypeError):
                    return None

            val = real_run(rows, jobs_for) if rows else None
        if key == "queue":
            if not isinstance(val, list):
                if key not in facts["unavailable"]:
                    facts["unavailable"].append(key)
                val = []
            elif len(val) >= QUEUE_LIMIT:
                facts["unavailable"].append("queue pagination bound")
        facts[key] = val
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
        if cache and run is None and not (set(gh["unavailable"]) - {"queue pagination bound"}):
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
            "run": gh["run"], "newest_run": gh.get("newest_run"), "promotions": gh["promotions"], "queue": gh["queue"],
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
