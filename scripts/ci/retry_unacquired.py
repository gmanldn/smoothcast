"""Observe qualification capacity cancellations without admitting another run.

The former #6133 retry is superseded by #6461 and durable promotion recovery.
A capacity observation is not authorisation, including when mixed with red tests.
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
    """Classify first-attempt capacity evidence; never authorise a retry.

    The historical function name is retained for existing callers and tests.
    """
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
        print("no first-attempt capacity cancellation to report")
        return 0
    mixed = any(job.get("conclusion") not in ("success", "skipped", "neutral", "cancelled")
                for job in jobs)
    detail = "mixed failure evidence" if mixed else "capacity evidence only"
    print(f"capacity cancellation in run {run_id}: {detail}; explicit promotion recovery required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
