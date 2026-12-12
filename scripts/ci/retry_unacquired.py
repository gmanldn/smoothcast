"""Re-run a qualification run once when a job was cancelled before it ever started (#6133).

A hosted-runner capacity cancellation leaves a job cancelled with no steps. A real
test failure, a timeout after steps ran, or any run already retried is left alone.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys


def never_acquired(job: dict) -> bool:
    """True for a job cancelled without a single step having started."""
    return job.get("conclusion") == "cancelled" and not job.get("steps")


def should_retry(jobs: list[dict], *, run_attempt: int) -> bool:
    """Retry once, and only when every cancelled job was a never-acquired one."""
    if run_attempt != 1:
        return False
    cancelled = [job for job in jobs if job.get("conclusion") == "cancelled"]
    return bool(cancelled) and all(never_acquired(job) for job in cancelled)


def main() -> int:
    repo, run_id = os.environ["GITHUB_REPOSITORY"], os.environ["RUN_ID"]
    attempt = int(os.environ["RUN_ATTEMPT"])
    listing = subprocess.run(
        ["gh", "api", "--paginate", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100",
         "--jq", ".jobs[]"], capture_output=True, text=True, timeout=60, check=True).stdout
    jobs = [json.loads(line) for line in listing.splitlines() if line.strip()]
    if not should_retry(jobs, run_attempt=attempt):
        print("no capacity cancellation to retry")
        return 0
    subprocess.run(["gh", "run", "rerun", run_id, "--failed", "--repo", repo], timeout=60, check=True)
    print(f"re-ran failed jobs of run {run_id} once")
    return 0


if __name__ == "__main__":
    sys.exit(main())
