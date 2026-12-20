#!/usr/bin/env python3
"""Read-only, exact-develop-SHA GitHub Actions verdict; never closes an issue.

    python3 scripts/ci/head_verdict.py [--json] [--head SHA]

Zero exit means current develop passed the exact-SHA regression gate and all
observed push workflows. Manual release and hardware qualification are separate.
No stored tokens, CI writes, GUI, daemon, or third-party Python dependencies.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any, Callable

REPOSITORY = "gmanldn/smoothcast"
GATE = "Develop regression gate"
VERDICT_JOB = "Exact-SHA regression verdict"
# A PATCH-class push gate passes by policy with every suite skipped (#3555).
PATCH_VERDICT_JOB = "PATCH: not qualified (no suites run)"
PATCH_WORKFLOW = "Automatic develop PATCH"
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


class VerdictError(RuntimeError):
    """Remote data unavailable or malformed; no verification is assumed."""


def _api(path: str) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["gh", "api", path], text=True, capture_output=True,
            timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VerdictError(f"gh api unavailable: {type(exc).__name__}") from exc
    if result.returncode:
        raise VerdictError(
            f"gh api failed (exit {result.returncode}); check gh auth, "
            "repository access and the develop ref"
        )
    if len(result.stdout) > 2_000_000:
        raise VerdictError("GitHub API response exceeds 2 MB")
    try:
        value = json.loads(result.stdout)
    except (ValueError, UnicodeError) as exc:
        raise VerdictError("GitHub returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise VerdictError("GitHub returned a non-object JSON payload")
    return value


def _head(payload: dict[str, Any]) -> str:
    obj = payload.get("object")
    sha = obj.get("sha") if isinstance(obj, dict) else None
    if not isinstance(sha, str) or not SHA.fullmatch(sha.lower()):
        raise VerdictError("develop head unavailable or invalid")
    return sha.lower()


def _run_number(run: dict[str, Any]) -> tuple[int, int]:
    try:
        if isinstance(run["id"], bool):
            raise TypeError("boolean run id")
        return int(run["id"]), int(run.get("run_attempt") or 1)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise VerdictError("malformed GitHub Actions run identity") from exc


def _count(value: Any, default: int) -> int:
    """A usable non-negative API count; null/bool/garbage falls back to default."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return value


def _pending(conclusion: str | None, status: str) -> bool:
    return status != "completed" and conclusion is None


def inspect(
    repository: str = REPOSITORY,
    expected_sha: str | None = None,
    api: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not REPO.fullmatch(repository):
        raise VerdictError("repository must be owner/name")
    if expected_sha is not None:
        expected_sha = expected_sha.lower()
        if not SHA.fullmatch(expected_sha):
            raise VerdictError("--head must be a full 40/64-hex Git SHA")
    read = api or _api
    root = f"/repos/{repository}"
    current = _head(read(f"{root}/git/ref/heads/develop"))
    result: dict[str, Any] = {
        "repository": repository, "head": current, "run": None, "url": None,
        "software": "unknown", "release": "not_applicable", "verdict": "unknown",
        "software_qualified": False, "suites": "unknown",
        "checks": {}, "blockers": [],
    }
    if expected_sha is not None and expected_sha != current:
        result["verdict"] = "stale"
        result["blockers"] = ["requested SHA is not the current develop head"]
        return result
    runs_payload = read(f"{root}/actions/runs?head_sha={current}&per_page=50")
    runs = runs_payload.get("workflow_runs")
    if not isinstance(runs, list):
        raise VerdictError("GitHub Actions runs list missing")
    if len(runs) > 50 or _count(runs_payload.get("total_count"), 0) > 50:
        raise VerdictError("too many runs for one SHA: narrow the API query")
    selected = [
        item for item in runs if isinstance(item, dict)
        and item.get("head_sha") == current and item.get("event") == "push"
        and item.get("head_branch") in ("develop", None)
    ]
    gate_runs = [run for run in selected if run.get("name") == GATE]
    if not gate_runs:
        result["blockers"] = ["no push Develop regression gate run at exact develop SHA"]
        return result
    gate = max(gate_runs, key=_run_number)
    run_id = _run_number(gate)[0]
    result["run"] = run_id
    url = gate.get("html_url")
    result["url"] = url if isinstance(url, str) and url else (
        f"https://github.com/{repository}/actions/runs/{run_id}"
    )
    other: dict[str, dict[str, Any]] = {}
    for run in selected:
        name = run.get("name")
        if not isinstance(name, str) or name == GATE:
            continue
        if name not in other or _run_number(run) > _run_number(other[name]):
            other[name] = run
    statuses = {}
    for name, workflow in sorted(other.items()):
        status = workflow.get("status")
        conclusion = workflow.get("conclusion")
        if _pending(conclusion, status):
            statuses[name] = "pending"
        elif status == "completed" and conclusion == "success":
            statuses[name] = "passed"
        else:
            statuses[name] = "failed"
    result["checks"] = statuses
    jobs_payload = read(f"{root}/actions/runs/{run_id}/jobs?per_page=100")
    jobs = jobs_payload.get("jobs")
    if not isinstance(jobs, list) or len(jobs) > 100:
        raise VerdictError("GitHub Actions job list missing or oversized")
    if _count(jobs_payload.get("total_count"), len(jobs)) > 100:
        raise VerdictError("more than 100 jobs; cannot verify all required checks")
    by_name: dict[str, dict[str, Any]] = {}
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            raise VerdictError("malformed job entry")
        name = job["name"]
        if name in by_name:
            raise VerdictError(f"ambiguous duplicate job: {name}")
        by_name[name] = job
    problems = []
    pending = []
    verdict_job = by_name.get(VERDICT_JOB)
    untested = verdict_job is None and PATCH_VERDICT_JOB in by_name
    if untested:  # policy pass, not test evidence: never software-qualified
        verdict_job = by_name[PATCH_VERDICT_JOB]
    result["suites"] = "not_run" if untested else "ran"
    if verdict_job is None:
        pending.append(f"missing required job: {VERDICT_JOB}")
    elif _pending(verdict_job.get("conclusion"), verdict_job.get("status")):
        pending.append(f"{VERDICT_JOB}: pending")
    elif verdict_job.get("status") != "completed" or verdict_job.get("conclusion") != "success":
        problems.append(f"{VERDICT_JOB}: {verdict_job.get('conclusion') or 'unknown'}")
    for name, state in statuses.items():
        if name == PATCH_WORKFLOW:
            continue
        if state == "failed":
            problems.append(f"{name}: failed")
        elif state == "pending":
            pending.append(f"{name}: pending")
    if gate.get("status") == "completed" and gate.get("conclusion") not in ("success", None):
        problems.append(f"{GATE}: {gate.get('conclusion')}")
    elif _pending(gate.get("conclusion"), gate.get("status")):
        pending.append(f"{GATE}: pending")
    elif gate.get("status") != "completed" or gate.get("conclusion") != "success":
        problems.append(f"{GATE}: {gate.get('conclusion') or gate.get('status') or 'unknown'}")
    if problems:
        result["software"] = "failed"
    elif pending:
        result["software"] = "pending"
    else:
        result["software"] = "passed"
    # Keep administrative failure visible without calling it a regression.
    # The aggregate verdict and deployment eligibility remain fail-closed.
    result["release"] = statuses.get(PATCH_WORKFLOW, "not_applicable")
    if result["release"] == "failed":
        problems.append(f"{PATCH_WORKFLOW}: failed")
    elif result["release"] == "pending":
        pending.append(f"{PATCH_WORKFLOW}: pending")
    result["blockers"] = (problems + pending)[:12]
    if problems:
        result["verdict"] = "failed"
    elif pending:
        result["verdict"] = "pending"
    elif result["software"] == "passed":
        result["verdict"] = "green"
    else:
        result["verdict"] = "unknown"
    latest = _head(read(f"{root}/git/ref/heads/develop"))
    if latest != current:
        result["verdict"] = "stale"
        result["blockers"] = [f"develop moved to {latest}; recheck current head"]
    else:
        # A protected-main policy refusal is not a failure of the validated
        # software. Never infer success from a partial run or missing checks.
        result["software_qualified"] = bool(
            not untested
            and result["software"] == "passed"
            and result["verdict"] == "green"
            and gate.get("status") == "completed"
            and gate.get("conclusion") == "success"
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=REPOSITORY)
    parser.add_argument("--head", help="expected exact develop commit SHA")
    parser.add_argument("--json", action="store_true", help="compact machine output")
    parser.add_argument("--software-only", action="store_true",
                        help="exit zero only when exact-SHA software checks qualify")
    args = parser.parse_args(argv)
    try:
        result = inspect(args.repo, args.head)
    except VerdictError as exc:
        print(f"CI verdict unavailable: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    else:
        print(
            f"develop {result['head'][:12]} "
            f"software={result['software']} release={result['release']} "
            f"verdict={result['verdict']} "
            f"software_qualified={str(result['software_qualified']).lower()} "
            f"run={result['run'] or '-'}"
        )
        if result["url"]:
            print(result["url"])
        if result["suites"] == "not_run":
            print(f"  note: {PATCH_VERDICT_JOB}; untested, not exact-SHA test evidence")
        for blocker in result["blockers"]:
            print(f"  - {blocker}")
    if args.software_only:
        if result["software_qualified"]:
            return 0
        return 1 if result["software"] == "failed" or result["verdict"] == "failed" else 2
    return 0 if result["verdict"] == "green" else (
        1 if result["verdict"] == "failed" else 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
