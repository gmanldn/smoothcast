#!/usr/bin/env python3
"""Promotion lane deadlines from observed successful runs, and the lane verdict.

Deadlines come from successful hosted jobs, per lane and platform, with
headroom. Runner startup, test or build execution and evidence upload are
budgeted separately so a timeout in one phase still leaves a diagnostic record.
Data lives in ``lane_deadlines.json``; regenerate with
``python3 scripts/ci/lane_deadlines.py regenerate --runs 30``.
A timed-out or cancelled lane never supplies a passing verdict (``lane_verdict``).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Mapping, Optional

DATA = Path(__file__).with_name("lane_deadlines.json")
SCHEMA = 1
PHASES = ("startup", "execution", "upload")
HEADROOM = 2.0
MAX_HEADROOM = 1.25  # also clear the slowest success ever observed
PERCENTILE = 0.95
MIN_SAMPLES = 5
FLOOR_MINUTES = {"startup": 5, "execution": 10, "upload": 3}  # a flaky false timeout latches CI_BLOCKED
UPLOAD_CAP_MINUTES = 10  # an upload is diagnostic evidence; it never gets a long deadline
PLATFORMS = (("ubuntu", "linux"), ("macos", "macos"), ("windows", "windows"))
_UPLOAD = re.compile(r"upload|preserve|artifact|evidence|^post |^complete job", re.I)
_STARTUP = re.compile(r"^set up|^run actions/|install|restore|cache|^read the installed|^initialize|"
                      r"^download|ensure|^checkout", re.I)
_MATRIX = re.compile(r"\s*\([^()]*\)\s*$")


def platform_of(labels: Iterable[str]) -> str:
    for label in labels or ():
        for prefix, name in PLATFORMS:
            if str(label).lower().startswith(prefix):
                return name
    return "unknown"


def lane_of(job_name: str) -> str:
    """Matrix values are not part of the lane; the platform is recorded separately."""
    return _MATRIX.sub("", job_name or "").strip()


def phase_of(step_name: str, started_execution: bool) -> str:
    """Upload and post steps are upload; setup before the first test or build step is startup."""
    if _UPLOAD.search(step_name):
        return "upload"
    if not started_execution and _STARTUP.search(step_name):
        return "startup"
    return "execution"


def _ts(value) -> Optional[float]:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def job_phases(job: Mapping) -> Optional[dict]:
    """Seconds per phase for one completed successful job; None when unusable."""
    if job.get("conclusion") != "success" or job.get("status") != "completed":
        return None
    seconds = dict.fromkeys(PHASES, 0.0)
    executing = False
    steps = job.get("steps")
    if not isinstance(steps, list) or not steps:
        return None
    for step in steps:
        if step.get("conclusion") != "success":
            continue  # a skipped step costs nothing and proves nothing
        start, end = _ts(step.get("started_at")), _ts(step.get("completed_at"))
        if start is None or end is None or end < start:
            return None
        phase = phase_of(str(step.get("name", "")), executing)
        executing = executing or phase == "execution"
        seconds[phase] += end - start
    return seconds


def percentile(values: list[float], fraction: float = PERCENTILE) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def budget_minutes(phase: str, p95_seconds: float, max_seconds: float = 0.0) -> int:
    need = max(p95_seconds * HEADROOM, max_seconds * MAX_HEADROOM)
    minutes = max(FLOOR_MINUTES[phase], math.ceil(need / 60))
    return min(minutes, UPLOAD_CAP_MINUTES) if phase == "upload" else minutes


def summarise(jobs: Iterable[Mapping]) -> dict:
    """lane -> platform -> observed p95 seconds and budgets; lanes with too few samples are omitted."""
    samples: dict = {}
    for job in jobs:
        phases = job_phases(job)
        if phases is not None:
            key = (lane_of(str(job.get("name", ""))), platform_of(job.get("labels")))
            samples.setdefault(key, []).append(phases)
    lanes: dict = {}
    for (lane, platform), rows in sorted(samples.items()):
        if len(rows) < MIN_SAMPLES:
            continue
        entry = {"samples": len(rows)}
        for phase in PHASES:
            p95 = percentile([row[phase] for row in rows])
            entry[f"{phase}_p95_s"] = round(p95)
            peak = max(row[phase] for row in rows)
            entry[f"{phase}_max_s"] = round(peak)
            entry[f"{phase}_min"] = budget_minutes(phase, p95, peak)
        entry["job_min"] = sum(entry[f"{phase}_min"] for phase in PHASES)
        lanes.setdefault(lane, {})[platform] = entry
    return lanes


def render(lanes: Mapping, runs: int, when: str) -> str:
    return json.dumps({"schema": SCHEMA, "generated": when, "runs": runs, "headroom": HEADROOM,
                       "percentile": PERCENTILE, "lanes": lanes}, indent=1, sort_keys=True) + "\n"


def load(path: Path = DATA) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA or not isinstance(data.get("lanes"), dict):
        raise ValueError("unreadable lane deadline data")
    return data


def deadline(data: Mapping, lane: str, platform: str) -> Optional[dict]:
    return data.get("lanes", {}).get(lane, {}).get(platform)


# Workflow lanes whose jobs carry deadlines: lane -> (workflow file, job id, platform).
LANE_JOBS = {
    "Browser shard": ("qualify-test.yml", "browser-shards", "linux"),
    "Regressions / Regression suite": ("develop-regressions.yml", "portable", "linux"),
    "Verify / Portable regressions": ("verify.yml", "portable-tests", "linux"),
}


def workflow_problems(job: Mapping, budget: Mapping, label: str = "job") -> list[str]:
    """Why a workflow job's deadlines cannot leave a diagnostic record. Pure.

    The job deadline must cover startup, execution and upload budgets; a bounded
    execution step must end early enough for an always-run, bounded upload.
    """
    problems = []
    steps = job.get("steps") or []
    timeout = job.get("timeout-minutes")
    if not isinstance(timeout, int) or timeout < budget["job_min"]:
        problems.append(f"{label}: job timeout {timeout} below observed budget {budget['job_min']} min")
    execs = [s for s in steps if isinstance(s.get("timeout-minutes"), int)
             and not _UPLOAD.search(str(s.get("name", "")))]
    if not execs:
        problems.append(f"{label}: no bounded execution step")
    for step in execs:
        if isinstance(timeout, int) and step["timeout-minutes"] > timeout - budget["startup_min"] - budget["upload_min"]:
            problems.append(f"{label}: step {step.get('name')!r} leaves no time for startup and upload")
    uploads = [s for s in steps if "upload-artifact" in str(s.get("uses"))]
    if not uploads:
        problems.append(f"{label}: no evidence upload step")
    for step in uploads:
        if str(step.get("if", "")).replace(" ", "") != "always()":
            problems.append(f"{label}: upload {step.get('name')!r} must run if: always()")
        if not isinstance(step.get("timeout-minutes"), int) or step["timeout-minutes"] > UPLOAD_CAP_MINUTES:
            problems.append(f"{label}: upload {step.get('name')!r} needs a bounded timeout-minutes")
    return problems


# ---- verdict: a timed-out, cancelled or unevidenced lane never passes -------------------

PASS, RED, BLOCKED = "pass", "red", "blocked"


def lane_verdict(result: Optional[str], evidence_present: bool, *, evidence_timed_out: bool = False) -> str:
    """pass only for a successful lane with its evidence; timeout or cancel is blocked, not pass."""
    if result == "failure":
        return RED
    if result != "success" or evidence_timed_out:
        return BLOCKED  # timed_out, cancelled, skipped, unfinished or unknown
    return PASS if evidence_present else BLOCKED


def promotion_verdict(required: Iterable[str], lanes: Mapping[str, tuple]) -> str:
    """Overall verdict over required lanes: lane name -> (result, evidence_present[, timed_out])."""
    verdicts = []
    for name in required:
        row = lanes.get(name)
        verdicts.append(BLOCKED if row is None else lane_verdict(row[0], row[1], evidence_timed_out=len(row) > 2 and bool(row[2])))
    if not verdicts or BLOCKED in verdicts:
        return BLOCKED
    return RED if RED in verdicts else PASS


# ---- regeneration (network; not used by tests) -----------------------------------------

def _gh(path: str) -> dict:
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60, check=True).stdout
    return json.loads(out)


def fetch_jobs(repo: str, runs: int) -> tuple[list[dict], int]:
    listing = _gh(f"repos/{repo}/actions/workflows/qualify-test.yml/runs?per_page=100&status=completed")
    rows = [r for r in listing.get("workflow_runs", [])
            if (_ts(r.get("updated_at")) or 0) - (_ts(r.get("run_started_at")) or 0) > 480][:runs]
    jobs: list[dict] = []
    for row in rows:
        jobs += _gh(f"repos/{repo}/actions/runs/{row['id']}/jobs?per_page=100&filter=latest").get("jobs", [])
    return jobs, len(rows)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    regen = sub.add_parser("regenerate")
    regen.add_argument("--repo", default="gmanldn/smoothcast")
    regen.add_argument("--runs", type=int, default=30)
    regen.add_argument("--jobs-json", help="read saved jobs payloads instead of calling the API")
    args = parser.parse_args(argv)
    if args.jobs_json:
        payloads = [json.loads(t) for t in (f.read_text(encoding="utf-8")
                    for f in sorted(Path(args.jobs_json).glob("jobs_*.json"))) if t.startswith("{")]
        jobs = [j for p in payloads for j in p.get("jobs", [])]
        runs = len(payloads)
    else:
        jobs, runs = fetch_jobs(args.repo, args.runs)
    DATA.write_text(render(summarise(jobs), runs, dt.date.today().isoformat()), encoding="utf-8")
    print(f"wrote {DATA} from {runs} runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
