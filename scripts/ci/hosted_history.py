#!/usr/bin/env python3
"""Authenticated qualify-run history as ``HostedObservation`` rows (PROMOTION_SHIELD §2).

``result_cache.reusable_hosted_observation`` must never schedule a skip from a
self-asserted artifact. This is the trusted loader it asks for: it reads job outcomes
from the GitHub run service itself and keeps only runs of OUR qualify workflow, in OUR
repository, started by ``workflow_dispatch``. It is read-only and not wired into any
workflow: it cannot change a verdict until a lane opts in.

Fail closed. Any API error, malformed field or over-large history returns ``None`` (no
history), never a partial list, so a hidden later red can not expose an older green.
Cancelled, timed-out and unfinished jobs are ``incomplete`` rows: they are kept so they
shadow older passes instead of vanishing.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import subprocess
import sys
from typing import Callable, Optional

from result_cache import HostedObservation

REPOSITORY = "gmanldn/smoothcast"
WORKFLOW_PATH = ".github/workflows/qualify-test.yml"
MAX_RUNS = 100
OUTCOMES = {"success": "passed", "failure": "failed", "skipped": "skipped"}
Fetch = Callable[[str], dict]


def _key(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _epoch(stamp: str) -> int:
    return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())


def _run_authentic(run: dict, repo: str) -> bool:
    return (run.get("path") == WORKFLOW_PATH and run.get("event") == "workflow_dispatch"
            and (run.get("repository") or {}).get("full_name") == repo
            and (run.get("head_repository") or {}).get("full_name") == repo
            and run.get("status") == "completed")


def load(fetch: Fetch, *, repo: str = REPOSITORY, selector: str = "full") -> Optional[list]:
    """Return observations for every completed authentic run, or ``None`` on any doubt."""
    try:
        runs = fetch(f"repos/{repo}/actions/workflows/qualify-test.yml/runs"
                     f"?status=completed&per_page={MAX_RUNS}")["workflow_runs"]
        if len(runs) > MAX_RUNS:
            return None
        rows = []
        for run in runs:
            if not _run_authentic(run, repo):
                continue
            jobs = fetch(f"repos/{repo}/actions/runs/{run['id']}/attempts/"
                         f"{run['run_attempt']}/jobs?per_page=100")["jobs"]
            for job in jobs:
                if job.get("status") != "completed":
                    return None
                outcome = OUTCOMES.get(job.get("conclusion"), "incomplete")
                rows.append(HostedObservation(
                    case=str(job["name"]), input_key=_key("sha", run["head_sha"]),
                    environment_key=_key("job", str(job["name"]),
                                         ",".join(sorted(job.get("labels") or []))),
                    selector_key=_key("selector", selector),
                    source_sha=run["head_sha"], run_id=int(run["id"]),
                    attempt=int(run["run_attempt"]),
                    artifact_sha256=_key("job", str(job["id"]), str(job.get("conclusion"))),
                    completed_at=_epoch(job["completed_at"]), outcome=outcome,
                    complete=outcome != "incomplete"))
        return rows if all(r.valid() for r in rows) else None
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return None


def gh_fetch(endpoint: str) -> dict:
    out = subprocess.run(["gh", "api", endpoint], check=True, capture_output=True,
                         text=True, timeout=60).stdout
    return json.loads(out)


def main() -> int:
    rows = load(gh_fetch)
    if rows is None:
        print("history=unavailable")
        return 1
    print(f"history=ok observations={len(rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
