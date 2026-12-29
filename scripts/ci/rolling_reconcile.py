#!/usr/bin/env python3
"""Recover a missed or failed rolling installer build, a bounded number of times (#10361).

A push can be missed and a hosted build can fail for reasons outside the source. This looks
at the newest version on develop and picks one action: leave it, start the missing build, or
re-run the failed part. It waits longer after each failure and stops after MAX_ATTEMPTS, then
fails so the gap is visible. It never publishes, tags or changes source, and an older version
is never retried, because a newer one replaces it.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys

WORKFLOW = "rolling-native-installers.yml"
MAX_ATTEMPTS = 3
GRACE = timedelta(minutes=10)
BACKOFF = timedelta(minutes=15)


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def decide(runs: list[dict], *, covering: set[str], bumped_at: datetime, now: datetime) -> tuple[str, str, int]:
    """Return ``(action, reason, run id)``; the action is ok, wait, dispatch, rerun or stop.

    ``covering`` holds the commits that carry the newest version.
    """
    if any(run["status"] != "completed" for run in runs):
        return "wait", "a build is already running or queued", 0
    mine = [run for run in runs if run["head_sha"] in covering]
    if any(run["conclusion"] == "success" for run in mine):
        return "ok", "the newest version is built on every target", 0
    if not mine:
        if now - bumped_at < GRACE:
            return "wait", "the version was bumped moments ago", 0
        return "dispatch", "no build was requested for the newest version", 0
    attempts = sum(run["run_attempt"] for run in mine)
    last = max(mine, key=lambda run: _when(run["updated_at"]))
    if attempts >= MAX_ATTEMPTS:
        return "stop", f"{attempts} attempts failed; a person must look at run {last['id']}", last["id"]
    ready = _when(last["updated_at"]) + BACKOFF * 2 ** (attempts - 1)
    if now < ready:
        return "wait", f"attempt {attempts} failed; next try after {ready:%H:%M} UTC", last["id"]
    return "rerun", f"attempt {attempts} ended as {last['conclusion']}", last["id"]


def _output(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=120, check=True).stdout.strip()


def act(action: str, run_id: int, conclusion: str, repo: str) -> None:
    base = f"repos/{repo}/actions"
    if action == "dispatch":
        _output("gh", "api", "--method", "POST", f"{base}/workflows/{WORKFLOW}/dispatches",
                "-f", "ref=develop")
    elif action == "rerun":
        part = "rerun-failed-jobs" if conclusion == "failure" else "rerun"
        _output("gh", "api", "--method", "POST", f"{base}/runs/{run_id}/{part}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--dry-run", action="store_true", help="report the action without taking it")
    args = parser.parse_args(argv)
    bump = _output("git", "log", "-1", "--first-parent", "--format=%H", "--", "src/version.py")
    if not re.fullmatch(r"[0-9a-f]{40}", bump):
        print("refused: cannot find the newest version bump in this checkout", file=sys.stderr)
        return 1
    covering = {bump, *_output("git", "rev-list", f"{bump}..HEAD").split()}
    bumped_at = _when(_output("git", "show", "-s", "--format=%cI", bump))
    runs = json.loads(_output(
        "gh", "api", f"repos/{args.repo}/actions/workflows/{WORKFLOW}/runs?branch=develop&per_page=50",
        "--jq", "[.workflow_runs[] | {id, head_sha, status, conclusion, run_attempt, updated_at}]"))
    action, reason, run_id = decide(runs, covering=covering, bumped_at=bumped_at,
                                    now=datetime.now(timezone.utc))
    line = f"Rolling installers for {bump[:12]}: {action} - {reason}"
    print(line)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    if not args.dry_run:
        act(action, run_id, next((r["conclusion"] for r in runs if r["id"] == run_id), ""), args.repo)
    return 1 if action == "stop" else 0


if __name__ == "__main__":
    raise SystemExit(main())
