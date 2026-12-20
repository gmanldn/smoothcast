#!/usr/bin/env python3
"""Plan lazy qualification of ``develop`` and fast-forward ``test`` to a green SHA.

``develop`` integrates instantly and is never gated. ``test`` is CI-owned and
always names the newest develop commit on which *every* qualification lane ran
and passed. It only ever fast-forwards, so its tip is byte-for-byte the tested
commit. ``main`` is owner-controlled and is never read or written here.

    promote_test.py plan --sha SHA              # qualify this push? (GITHUB_OUTPUT lines)
    promote_test.py promote --sha SHA --run-url URL [--run-id N --evidence-dir D] [--strict]
    promote_test.py red --sha SHA --run-url URL --lane NAME=RESULT ...
    promote_test.py mark --from PREVIOUS_TEST --sha SHA --run-url URL

``mark`` comments once on every open ticket referenced by a commit in
``PREVIOUS_TEST..SHA`` after that range qualified green: the singleton run
tested them together. The comment is a notice; the run stays the evidence.

By default a snapshot is green when every lane passed, or when each failing test
id (from the run's JUnit) is already in ``docs/test-baseline.json`` at the current
``test`` tip: no new failures (#3697, scripts/ci/qualify_baseline.py). Crashes,
timeouts, cancellations, missing lanes and failures without JUnit still block.
``--strict`` restores all-green for when the baseline reaches zero.

Exit status: 0 done, 10 nothing to do, 11 blocked by new failures, 1 refused
(ancestry, API or bad input).
Only git and the ``gh`` CLI are needed; no third-party packages.
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import promotion_cycle as cycle
import promotion_state as pstate
import qualify_baseline as qb
import ticket_scope as scope

REPOSITORY = "gmanldn/smoothcast"
TEST = "test"
DEVELOP = "develop"
LABEL = "develop-not-promotable"
ISSUE_TITLE = "develop is not promotable to test"
NOTHING = 10
BLOCKED = 11  # lanes ran but the baseline-relative rule found new failures or no evidence
ID_LIMIT = 40  # failing ids listed per issue body; the rest are counted, not dropped silently
JOURNAL_LIMIT = 40
MARK_LIMIT = 100  # tickets commented per run; the rest are listed, not dropped silently
INCOMPLETE_RETRY_DELAY = 300
# One-time owner-approved recovery of the 29 November test tip (#4256).
_BOOTSTRAP_TEST = "66be282328d801b54849e1bbdd3f8f9feefa277f"
_BOOTSTRAP_BASELINE = "13fe7e0ded99f88fd433dde4f4e07aa923c75ef9"
# Automatic ticks share one admission policy; only explicit owner dispatch may
# repeat deterministic red, and incomplete admitted runs get one bounded retry.
AUTOMATIC_EVENTS = ("schedule", "push")
MARK_LOOKBACK_DAYS = 7  # a rerun of the same qualification finds its own markers
SHA = re.compile(r"[0-9a-f]{40}\Z")
# Same boundary rule as agent.py ticket_commits: #12 never matches #123 or 1#2.
_TICKET = re.compile(r"(?:^|[^0-9A-Za-z_&])#([1-9][0-9]{0,6})(?![0-9])")
_PART = re.compile(r"^(MAJOR|MINOR|PATCH)\s*=\s*(\d+)\s*$", re.MULTILINE)

Ancestor = Callable[[str, str], bool]


class PromoteError(Exception):
    """Promotion is unsafe or could not be proven; nothing may be written."""


# ---------------------------------------------------------------- decisions

def plan(sha: str, develop: str, test: Optional[str], is_ancestor: Ancestor, *,
         latest_push: bool = False) -> tuple[bool, str]:
    """Should this snapshot be qualified? Returns (qualify, reason). Pure."""
    if test is None:
        raise PromoteError("the test branch does not exist; the owner must seed it")
    if is_ancestor(sha, test):
        return False, "already promoted: test contains this commit"
    if not is_ancestor(test, sha):
        raise PromoteError("test is not an ancestor of this commit; refusing a non-fast-forward")
    if not is_ancestor(sha, develop):
        raise PromoteError("snapshot is no longer on develop")
    if latest_push and sha != develop:
        return False, "superseded push snapshot; newest develop head will be queued"
    if sha != develop:
        # High commit velocity must not starve qualification: the scheduled
        # event pins a valid ancestor even if develop advanced during checkout.
        return True, "pinned develop snapshot, newer changes wait for next cycle"
    return True, "newest develop head, not yet promoted"


def promotable(sha: str, develop: str, test: Optional[str], is_ancestor: Ancestor) -> bool:
    """May the tested SHA become test now? False means nothing to do. Pure.

    develop may have moved on while the lanes ran: the tested commit is still
    promoted, provided it is on develop and test fast-forwards to it.
    """
    if test is None:
        raise PromoteError("the test branch does not exist; the owner must seed it")
    if not is_ancestor(sha, develop):
        raise PromoteError("tested commit is no longer on develop; refusing to promote")
    if is_ancestor(sha, test):
        return False
    if not is_ancestor(test, sha):
        raise PromoteError("test is not an ancestor of the tested commit; refusing a non-fast-forward")
    return True


def qualified(lanes: dict[str, str]) -> bool:
    """Every lane must have run and passed; skipped or missing is never a pass."""
    return bool(lanes) and all(result == "success" for result in lanes.values())


def parse_lanes(items: list[str]) -> dict[str, str]:
    lanes = {}
    for item in items:
        name, sep, result = item.partition("=")
        if not sep or not name or not result:
            raise PromoteError(f"lane must be NAME=RESULT, got {item!r}")
        lanes[name] = result
    return lanes


def version_label(source: str) -> str:
    parts = {name: int(value) for name, value in _PART.findall(source)}
    if set(parts) != {"MAJOR", "MINOR", "PATCH"}:
        raise PromoteError("cannot read MAJOR.MINOR.PATCH from src/version.py")
    return "v{MAJOR}.{MINOR}.{PATCH}".format(**parts)


def promote_branch(sha: str) -> str:
    return f"promote/test-{sha[:12]}"


def passes_branch(version: str) -> str:
    """``x.y.z_PASSES_TESTS``: the marker for a snapshot that fully qualified (#3697)."""
    bare = version[1:] if version.startswith("v") else version
    if not re.fullmatch(r"\d+\.\d+\.\d+", bare):
        raise PromoteError(f"not a x.y.z version: {version!r}")
    return f"{bare}_PASSES_TESTS"


def mark_passed(repo: str, version: str, sha: str, call=None) -> str:
    """Create the marker branch at the qualified commit. Create-only; never moves.

    Returns "created" or "exists". An existing marker at a different commit is an
    error: a version names exactly one qualified snapshot.
    """
    call = call or api
    name = passes_branch(version)
    if call(f"repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{name}", "sha": sha},
            ok_missing=True) is not None:
        return "created"
    existing = call(f"repos/{repo}/git/ref/heads/{name}")
    if existing["object"]["sha"] != sha:
        raise PromoteError(f"{name} already marks a different commit")
    return "exists"


def pr_title(version: str, sha: str) -> str:
    return f"Promote {version} ({sha[:8]}) to test"


def pr_body(*, sha: str, previous: str, version: str, previous_version: str,
            subjects: list[str], total: int, run_url: str, lanes: dict[str, str],
            known_red: int = 0) -> str:
    """Promotion record: what moved, what proved it. Pure."""
    from release_qualification import macos_native_advisory
    advisory = macos_native_advisory(version.removeprefix("v"))
    lines = [
        "Automatic promotion of a `develop` commit to `test` under owner #4754: "
        "required gates passed; native macOS qualification deferred (not a pass)."
        if advisory and not known_red else
        "Automatic promotion of a fully qualified `develop` commit to `test`."
        if not known_red else
        "Automatic promotion of a `develop` commit to `test`: no new failures against the "
        f"baseline ({known_red} known-red test id(s) remain; this is not an all-green claim).",
        "",
        f"- Tested commit: `{sha}` ({version})",
        f"- Previous test: `{previous}` ({previous_version})",
        f"- Integrated changes: {total}",
        f"- Evidence: {run_url}",
        "",
        ("## Qualification (exact commit, required lanes only; native macOS advisory)"
         if advisory else "## Qualification (exact commit, every lane ran)"),
    ]
    lines += [f"- {name}: **{result}**" for name, result in sorted(lanes.items())]
    lines += ["", "## Changes since the previous test"]
    lines += [f"- {subject}" for subject in subjects[:JOURNAL_LIMIT]]
    if total > JOURNAL_LIMIT:
        lines.append(f"- ... and {total - JOURNAL_LIMIT} more (`git log {previous[:12]}..{sha[:12]}`)")
    lines += [
        "",
        "`test` is fast-forwarded to the tested commit, so this PR is recorded as "
        "merged without a merge commit. CI evidence only: no hardware or device "
        "acceptance is claimed, and `main` stays owner-controlled.",
    ]
    return "\n".join(lines) + "\n"


def issue_body(*, sha: str, test: str, behind: int, run_url: str, lanes: dict[str, str],
               new_failures: Optional[dict] = None, reasons: Optional[list] = None) -> str:
    """Single tracking issue body, rewritten in place on every red run. Pure."""
    lines = [
        ("The admitted `develop` qualification was incomplete; `test` did not advance."
         if any(result not in ("success", "failure") for result in lanes.values())
         else "The newest fully tested `develop` commit could not advance `test`."),
        "",
        f"- Failing commit: `{sha}`",
        f"- Last promoted (test): `{test}`",
        f"- Unpromoted changes on develop: {behind}",
        f"- Run: {run_url}",
        "",
        "## Lanes",
    ]
    lines += [f"- {name}: **{result}**" for name, result in sorted(lanes.items())]
    if reasons:
        lines += ["", "## Why it is not promotable"] + [f"- {reason}" for reason in reasons[:ID_LIMIT]]
    if new_failures:
        lines += ["", "## New failing tests (not in the baseline at test)"]
        shown = 0
        for job, ids in sorted(new_failures.items()):
            lines.append(f"- {job}")
            for item in ids[:max(0, ID_LIMIT - shown)]:
                lines.append(f"  - `{item}`")
            shown += min(len(ids), max(0, ID_LIMIT - shown))
        total = sum(len(ids) for ids in new_failures.values())
        if total > shown:
            lines.append(f"- ... and {total - shown} more in the run's JUnit")
    lines += [
        "",
        "Nothing here blocks `develop`. Fix the failing lanes; the next green run "
        "promotes `test` and closes this issue. Updated in place by "
        "`scripts/ci/promote_test.py`; do not edit by hand.",
    ]
    return "\n".join(lines) + "\n"


def covered_tickets(messages: str) -> list[int]:
    """Ticket numbers referenced by the tested commits, ascending. Pure.

    Pull requests and closed issues share the namespace; the caller skips them.
    """
    return sorted({int(number) for number in _TICKET.findall(messages)})


def tested_marker(issue: int, sha: str) -> str:
    return f"<!-- sc-tested v1 issue={issue} sha={sha} -->"


def tested_comment(*, issue: int, sha: str, previous: str, version: str, run_url: str,
                   known_red: int = 0, scoped: str = "") -> str:
    """Notice on a ticket covered by a green singleton qualification. Pure.

    Never starts with "claim" or mentions a claim release: agent.py's lease
    parser must ignore it. It records CI evidence only, never acceptance.
    """
    from release_qualification import macos_native_advisory
    advisory = macos_native_advisory(version.removeprefix("v"))
    verdict = (("passed required qualification gates (native macOS deferred, #4754)"
                if advisory else "passed every qualification lane") if not known_red else
               f"had no new failures against the baseline ({known_red} known-red test id(s) remain)")
    if scoped:
        head = (f"Tested (scoped): develop `{sha[:12]}` ({version}) was NOT promoted to `test`; "
                f"{scoped}. No failing test touches a file this ticket changed since "
                f"`{previous[:12]}`.\n")
    else:
        head = (f"Tested: develop `{sha[:12]}` ({version}) {verdict} "
                f"and was promoted to `test`. It includes this ticket's commits since the "
                f"previous test `{previous[:12]}`.\n")
    return (
        head +
        f"Evidence: {run_url}\n"
        "CI evidence only: acceptance, hardware and device checks are not asserted, "
        "and the ticket stays open until its acceptance is demonstrated.\n"
        f"{tested_marker(issue, sha)}\n"
    )


# ---------------------------------------------------------------- git / gh

def _run(command: list[str], stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise PromoteError(f"{command[0]} could not run: {type(exc).__name__}") from exc


def git(*args: str) -> str:
    result = _run(["git", *args])
    if result.returncode:
        raise PromoteError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def is_ancestor(ancestor: str, descendant: str) -> bool:
    code = _run(["git", "merge-base", "--is-ancestor", ancestor, descendant]).returncode
    if code not in (0, 1):
        raise PromoteError(f"cannot compare {ancestor[:12]} and {descendant[:12]}")
    return code == 0


def remote_tip(branch: str) -> Optional[str]:
    """Fetch and return the remote branch tip, or None when it does not exist."""
    listed = git("ls-remote", "--heads", "origin", f"refs/heads/{branch}")
    if not listed:
        return None
    tip = listed.split()[0]
    git("fetch", "--no-tags", "--quiet", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
    fetched = _check_sha(git("rev-parse", f"origin/{branch}"))
    if fetched != tip and not is_ancestor(tip, fetched):
        raise PromoteError(f"{branch} was rewritten while fetching; retry")
    return fetched


def api(path: str, method: str = "GET", payload: Optional[dict] = None, ok_missing: bool = False):
    command = ["gh", "api", "-X", method, path]
    if payload is not None:
        command += ["--input", "-"]
    result = _run(command, json.dumps(payload) if payload is not None else None)
    if result.returncode:
        if ok_missing and ("HTTP 404" in result.stderr or "HTTP 422" in result.stderr):
            return None
        raise PromoteError(f"gh api {method} {path} failed: {result.stderr.strip()[:300]}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def _check_sha(sha: str) -> str:
    if not SHA.fullmatch(sha):
        raise PromoteError("a full 40-character commit SHA is required")
    return sha


def _tracking_issues(repo: str) -> list[int]:
    """Open tracking issues, oldest first. Normally one; listing can lag a write."""
    found = api(f"repos/{repo}/issues?state=open&labels={LABEL}&per_page=10")
    return sorted(item["number"] for item in found if "pull_request" not in item)


# ------------------------------------------------------- baseline evidence

def read_at(rev: str, path: str) -> Optional[str]:
    """File text at a commit, or None when the path does not exist there."""
    result = _run(["git", "show", f"{rev}:{path}"])
    return result.stdout if result.returncode == 0 else None


def run_jobs(repo: str, run_id: int, get=api) -> dict:
    """Job name -> conclusion for the latest attempt of a run, bounded paging."""
    jobs: dict = {}
    for page in range(1, 6):
        payload = get(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100&page={page}")
        rows = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise PromoteError("qualification job list unavailable")
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("name"), str):
                jobs[row["name"]] = row.get("conclusion")
        if len(rows) < 100:
            return jobs
    raise PromoteError("qualification job list truncated")


def strict_run_jobs(repo: str, run_id: int, attempt: int, sha: str, get=api) -> dict:
    """Exact-attempt job metadata for the strict release verdict.

    Unlike the legacy baseline reader, refuse ambiguous names, incomplete
    pages and stale provenance. An unfinished job cannot supply a pass.
    """
    if (type(run_id) is not int or run_id <= 0 or type(attempt) is not int
            or attempt <= 0):
        raise PromoteError("invalid strict run identity")
    _check_sha(sha)
    jobs: dict = {}
    total = None
    for page in range(1, 6):
        payload = get(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
                      f"?per_page=100&page={page}")
        rows = payload.get("jobs") if isinstance(payload, dict) else None
        count = payload.get("total_count") if isinstance(payload, dict) else None
        if (not isinstance(rows, list) or len(rows) > 100 or type(count) is not int
                or not 0 < count <= 500 or (total is not None and count != total)):
            raise PromoteError("strict qualification job list unavailable or changing")
        total = count
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                    or not row["name"] or row["name"] in jobs):
                raise PromoteError("ambiguous strict qualification job identity")
            if (row.get("run_id") != run_id
                    or row.get("run_attempt", attempt) != attempt
                    or row.get("head_sha", sha) != sha):
                raise PromoteError("strict qualification job provenance mismatch")
            jobs[row["name"]] = (row.get("conclusion")
                                 if row.get("status") == "completed" else None)
        if len(jobs) == total:
            return jobs
        if len(rows) < 100 or len(jobs) > total:
            raise PromoteError("strict qualification job list truncated")
    raise PromoteError("strict qualification job list truncated")


def load_junit(jobs: dict, sha: str, evidence_dir: str, *,
               native_identity: tuple[int, int] | None = None) -> dict:
    """Load per-lane failing IDs; strict callers bind all JUnit to run/attempt."""
    if native_identity is not None and (len(native_identity) != 2 or
            any(type(value) is not int or value <= 0 for value in native_identity)):
        raise PromoteError("invalid regression evidence identity")
    junit: dict = {}
    for job in jobs:
        name = qb.artifact_name(job, sha)
        if name is None or jobs[job] == "skipped":
            continue
        directory = Path(evidence_dir) / name
        found = [f for f in sorted(directory.glob("*.xml"))
                 if f.is_file() and not f.is_symlink()]
        try:
            if native_identity is not None:
                run_id, attempt = native_identity
                provenance = directory / ("verify-identity.txt" if name.startswith("verify-")
                                          else "regression-identity.txt")
                if (directory.is_symlink() or provenance.is_symlink() or not provenance.is_file()
                        or provenance.stat().st_size > 128
                        or provenance.read_text(encoding="ascii").strip() != f"{sha} {run_id} {attempt}"):
                    junit[job] = None
                    continue
            if job in qb.REQUIRED_JOBS or job == "Verify / Focused behavioural contracts":
                # Pytest can emit a partial XML report after interruption.
                # Only an ordinary completed suite exit can excuse known reds.
                receipt = directory / "regression-exit.txt"
                if receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size > 16:
                    junit[job] = None
                    continue
                expected = {"success": "0", "failure": "1"}.get(jobs[job])
                if expected is None or receipt.read_text(encoding="ascii").strip() != expected:
                    junit[job] = None
                    continue
            junit[job] = (frozenset().union(*(qb.junit_failures(f.read_bytes()) for f in found))
                          if found else None)
        except (OSError, UnicodeError, qb.BaselineError):
            junit[job] = None
    return junit


def baseline_update_pr(repo: str, sha: str, failing: dict, call=api) -> Optional[int]:
    """Open a develop PR that shrinks the baseline file to this snapshot's failures.

    ``test`` must stay a prefix of develop, so the file travels develop-ward and
    rides the next snapshot; nothing is committed to ``test`` itself. Returns the
    PR number, or None when there is no file to shrink or nothing changed. Never
    writes a baseline that grew: that is refused.
    """
    old = qb.parse_baseline(read_at(sha, qb.BASELINE_PATH))
    if old is None:
        return None  # seeding is a one-time owner action (docs/RELEASE_FLOW.md)
    new = {job: frozenset(ids) for job, ids in failing.items() if ids}
    if qb.widened(old, new):
        raise PromoteError("refusing to write a baseline that grew")
    if new == {job: ids for job, ids in old.items() if ids}:
        return None
    branch = f"sc/test-baseline-{sha[:12]}"
    if call(f"repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": sha},
            ok_missing=True) is None:
        raise PromoteError(f"{branch} already exists; leaving it for review")
    current = call(f"repos/{repo}/contents/{qb.BASELINE_PATH}?ref={branch}")
    text = qb.render_baseline(sha, new)
    call(f"repos/{repo}/contents/{qb.BASELINE_PATH}", "PUT", {
        "message": f"chore(test): shrink the test baseline to {sum(map(len, new.values()))} known-red id(s)",
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        "sha": current["sha"], "branch": branch})
    pull = call(f"repos/{repo}/pulls", "POST", {
        "title": f"chore(test): shrink test baseline after promoting {sha[:12]}",
        "body": f"Written by the promoter after `test` advanced to `{sha}`: this snapshot's failing set "
                "is the next baseline (it may only shrink).", "head": branch, "base": DEVELOP})
    return pull["number"]


def judge(args, sha: str, test: str, lanes: dict) -> qb.Verdict:
    """Baseline-relative verdict for a snapshot with failing lanes; never raises on red."""
    if any(result not in ("success", "failure") for result in lanes.values()) or not lanes:
        raise PromoteError("a lane was skipped, cancelled or missing; refusing to promote")
    if args.strict:
        return qb.Verdict(False, ["strict mode: every lane must pass"])
    if args.run_id is None or not args.evidence_dir:
        return qb.Verdict(False, ["no run evidence supplied (--run-id and --evidence-dir)"])
    try:
        baseline = qb.parse_baseline(read_at(test, qb.BASELINE_PATH))
        if baseline is None and test == _BOOTSTRAP_TEST and not args.seed_baseline:
            # Owner-approved recovery (#4256), bounded to the original stalled
            # tip and existing approved baseline. No new debt may enter the seed.
            approved = qb.parse_baseline(read_at(_BOOTSTRAP_BASELINE, qb.BASELINE_PATH))
            candidate = qb.parse_baseline(read_at(sha, qb.BASELINE_PATH))
            if approved is None or candidate is None:
                return qb.Verdict(False, ["one-time bootstrap baseline missing"])
            if qb.widened(approved, candidate):
                return qb.Verdict(False, ["snapshot widens the approved bootstrap baseline"])
            baseline = candidate
        elif baseline is None and args.seed_baseline:
            baseline = qb.parse_baseline(read_at(sha, qb.BASELINE_PATH))  # owner-invoked seed
        elif baseline is not None:
            grown = qb.widened(baseline, qb.parse_baseline(read_at(sha, qb.BASELINE_PATH)) or {})
            if grown:
                return qb.Verdict(False, ["the snapshot widens the baseline file; it may only shrink: "
                                          + ", ".join(sorted(grown))])
        jobs = qb.gating_jobs(run_jobs(args.repo, args.run_id))
        return qb.evaluate(jobs, load_junit(jobs, sha, args.evidence_dir), baseline)
    except qb.BaselineError as exc:
        return qb.Verdict(False, [str(exc)])


def set_output(**values) -> None:
    """Expose step outputs to later jobs (GITHUB_OUTPUT); a no-op outside Actions."""
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.writelines(f"{key}={str(value).lower()}\n" for key, value in values.items())


# ---------------------------------------------------------------- commands

def _timestamp(value) -> float:
    try:
        if not isinstance(value, str):
            raise ValueError("missing timestamp")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        return parsed.timestamp()
    except (ValueError, OverflowError) as exc:
        raise PromoteError("invalid qualification timestamp") from exc


def _run_rows(payload) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list):
        raise PromoteError("qualification history unavailable")
    rows = payload["workflow_runs"]
    if len(rows) > 100 or any(not isinstance(row, dict) or type(row.get("id")) is not int
                              for row in rows):
        raise PromoteError("invalid qualification history")
    return rows


def qualification_due(repo: str, sha: str, run_id: int, event: str, now: float,
                      get=api) -> tuple[bool, str]:
    """Admit changed heads immediately; retry an incomplete exact SHA once.

    The workflow's singleton owns serialization. Inspect only exact-SHA history:
    neither a previous candidate's duration nor a no-op tick spends this budget.
    An attempt that wrote no promotion receipt (the workflow's own incomplete
    marker job ran) produced no verdict, so a refused token/API call there is not
    proof of a deterministic red and keeps the bounded retry (#4833).
    """
    if event == "workflow_dispatch":
        return True, "explicit owner retry"
    endpoint = f"repos/{repo}/actions/workflows/qualify-test.yml/runs"
    exact = _run_rows(get(endpoint + f"?branch=develop&head_sha={sha}&status=completed&per_page=100"))
    if len(exact) >= 100:
        return False, "unchanged snapshot history saturated; manual review required"
    attempts = []
    for row in exact:
        if row["id"] == run_id:
            continue
        payload = get(f"repos/{repo}/actions/runs/{row['id']}/jobs?per_page=100")
        jobs = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(jobs, list) or len(jobs) >= 100:
            raise PromoteError("qualification job history unavailable or truncated")
        if any(isinstance(job, dict) and job.get("name") in
               ("Regressions / Classify release bump", "Verify / Test lane")
               and job.get("conclusion") != "skipped" and job.get("started_at")
               for job in jobs):
            # A cancelled or timed-out attempt is incomplete; so is one whose own
            # incomplete marker job actually ran, because the marker is written only
            # when no promotion receipt exists. Only a red receipt ends the budget.
            incomplete = row.get("conclusion") in ("cancelled", "timed_out") or any(
                isinstance(job, dict) and (job.get("conclusion") in ("cancelled", "timed_out")
                                           or (job.get("name") == qb.INCOMPLETE_JOB
                                               and job.get("started_at")))
                for job in jobs)
            attempts.append((row, incomplete))
            # One completed deterministic attempt or two incomplete attempts
            # already prove this exact SHA is not due. Do not spend another
            # API request per historical no-op tick once the verdict is fixed.
            if not incomplete or len(attempts) >= 2:
                return False, "unchanged snapshot already attempted; await new develop or manual retry"
    if not attempts:
        return True, "unattempted snapshot; no cooldown"
    if len(attempts) == 1 and attempts[0][1]:
        if now - _timestamp(attempts[0][0].get("updated_at")) >= INCOMPLETE_RETRY_DELAY:
            return True, "one bounded retry of incomplete qualification"
        return False, "incomplete qualification retry backoff"
    return False, "unchanged snapshot already attempted; await new develop or manual retry"


EARLY_JOB = "Early portable rejection proof"
RECOVERY_JOB = "Dispatch recovery for definitively red candidate"
# These non-JUnit checks cannot be excused by a test-id baseline.
HARD_RED_JOBS = frozenset({
    "Regressions / Classify release bump", "Verify / Fast syntax",
    "Verify / Ruff lint", "Verify / Type check (mypy)", "Verify / Dependency audit (pip-audit)",
    "Verify / Mesh protocol safety (headless)", "Verify / Fake Cast reliability benchmark",
    "Verify / FFmpeg MKV/SRT runtime integration",
})


def definitive_rejection(jobs: dict, junit: dict, baseline, *, strict: bool) -> list[str]:
    """Only irreversible red proof; never infer failure from pending/missing evidence."""
    red = []
    for name, result in sorted(jobs.items()):
        if result not in ("failure", "cancelled", "timed_out"):
            continue
        if name in HARD_RED_JOBS or (strict and name in qb.STRICT_RELEASE_JOBS):
            red.append(f"{name}: {result}")
        elif result == "failure" and baseline is not None and qb.artifact_name(name, ""):
            fresh = (junit.get(name) or frozenset()) - baseline.get(name, frozenset())
            if fresh:
                red.append(f"{name}: {len(fresh)} failing id(s) outside the approved baseline")
    return red


def cmd_early_rejection(args) -> int:
    sha = _check_sha(args.sha)
    run = api(f"repos/{args.repo}/actions/runs/{args.run_id}")
    if (run.get("head_sha") != sha or run.get("head_branch") != DEVELOP
            or run.get("run_attempt") != int(os.environ["GITHUB_RUN_ATTEMPT"])):
        raise PromoteError("early rejection run identity mismatch")
    test = remote_tip(TEST)
    if test is None:
        raise PromoteError("test tip unavailable")
    if is_ancestor(sha, test):
        set_output(rejected=False)
        return 0
    # Use the approved bootstrap baseline, not a potentially smaller candidate
    # baseline. This is deliberately conservative: unknown history never opens
    # a recovery slot, and approved red may only shrink thereafter.
    baseline = qb.parse_baseline(read_at(test, qb.BASELINE_PATH))
    if baseline is None and test == _BOOTSTRAP_TEST:
        baseline = qb.parse_baseline(read_at(_BOOTSTRAP_BASELINE, qb.BASELINE_PATH))
    strict = args.strict or version_label(git("show", f"{sha}:src/version.py")).startswith(
        ("v2.6.", "v2.7.", "v2.8."))
    jobs = run_jobs(args.repo, args.run_id)
    reasons = definitive_rejection(jobs, load_junit(jobs, sha, args.evidence_dir), baseline, strict=strict)
    set_output(rejected=bool(reasons))
    print("Definitive rejection: " + ("; ".join(reasons) if reasons else "not proved; preserve normal admission"))
    return 0


def recovery_admission(repo: str, sha: str, current: int, parent: int | None, *, get=api,
                       ancestor=is_ancestor) -> tuple[bool, str]:
    """Two fixed workflow slots; recovery needs an older run's explicit proof.

    Never cancel a running candidate. Uncertain/duplicate/competing admission
    defers to the next ordinary tick. Recovery does not recursively dispatch.
    """
    endpoint = f"repos/{repo}/actions/workflows/qualify-test.yml/runs"
    payload = get(endpoint + "?branch=develop&status=in_progress&per_page=100")
    active = _run_rows(payload)
    if len(active) >= 100 or payload.get("total_count", len(active)) > len(active):
        # Retry without the branch query filter and verify the complete result.
        alternate = get(endpoint + "?status=in_progress&per_page=100")
        active = _run_rows(alternate)
        if (len(active) >= 100 or alternate.get("total_count") != len(active)
                or len({row["id"] for row in active}) != len(active)
                or any(not isinstance(row.get("head_branch"), str)
                       or not row["head_branch"] for row in active)
                or not any(row["id"] == current and row["head_branch"] == DEVELOP
                           for row in active)):
            raise PromoteError("active qualification history truncated")
        active = [row for row in active if row["head_branch"] == DEVELOP]
    others = [row for row in active if row["id"] != current]
    if parent is None:
        if others:
            return False, "another qualification slot is active"
        return True, "ordinary slot available"
    if parent == current or parent <= 0:
        raise PromoteError("invalid recovery parent")
    if any(row["id"] != parent for row in others):
        return False, "another qualification is active"
    previous = get(f"repos/{repo}/actions/runs/{parent}")
    previous_sha = previous.get("head_sha", "")
    if (previous.get("id") != parent or previous.get("head_branch") != DEVELOP
            or str(previous.get("path", "")).split("@", 1)[0] != ".github/workflows/qualify-test.yml"
            or not SHA.fullmatch(previous_sha) or previous_sha == sha
            or not ancestor(previous_sha, sha)):
        return False, "recovery parent is not an older qualification ancestor"
    # Only this conditional dispatch job can issue a recovery token. It is
    # created after the read-only definitive-red proof, never on a green candidate.
    payload = get(f"repos/{repo}/actions/runs/{parent}/jobs?per_page=100")
    rows = payload.get("jobs")
    if not isinstance(rows, list) or len(rows) >= 100:
        raise PromoteError("recovery parent job history unavailable")
    if not any(row.get("name") == RECOVERY_JOB and
               (row.get("status") == "in_progress" or row.get("conclusion") == "success")
               for row in rows if isinstance(row, dict)):
        return False, "recovery dispatch has no definitive-red proof"
    exact = _run_rows(get(endpoint + f"?branch=develop&head_sha={sha}&status=completed&per_page=100"))
    if len(exact) >= 100:
        return False, "exact recovery history saturated"
    for row in exact:
        if row["id"] == current:
            continue
        jobs = get(f"repos/{repo}/actions/runs/{row['id']}/jobs?per_page=100").get("jobs")
        if not isinstance(jobs, list) or len(jobs) >= 100:
            raise PromoteError("recovery attempt history unavailable")
        if any(job.get("name") in ("Regressions / Classify release bump", "Verify / Test lane")
               and job.get("started_at") and job.get("conclusion") != "skipped"
               for job in jobs if isinstance(job, dict)):
            return False, "recovery snapshot already attempted"
    return True, "bounded recovery slot: older candidate definitively rejected"

def cmd_plan(args) -> int:
    sha = _check_sha(args.sha)
    develop, test = remote_tip(DEVELOP), remote_tip(TEST)
    if develop is None:
        raise PromoteError("develop does not exist")
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if event == "workflow_dispatch" and os.environ.get("SC_QUALIFICATION_CONTINUATION") == "true":
        event = "push"  # internal dispatch is not an owner retry
    qualify, reason = plan(sha, develop, test, is_ancestor,
                           latest_push=args.cadence and event == "push")
    if qualify and args.cadence:
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        if not run_id.isdecimal() or event not in (*AUTOMATIC_EVENTS, "workflow_dispatch"):
            raise PromoteError("missing scheduled qualification identity")
        if args.guard_active or args.recovery_from is not None:
            if args.recovery_from is not None and event != "workflow_dispatch":
                raise PromoteError("recovery requires workflow_dispatch")
            due, why = recovery_admission(args.repo, sha, int(run_id), args.recovery_from,
                                          get=api, ancestor=is_ancestor)
            if not due:
                qualify, reason = False, why
        if qualify and args.recovery_from is None:
            due, why = qualification_due(args.repo, sha, int(run_id), event, time.time(), get=api)
            if not due:
                qualify, reason = False, why
    print(f"qualify={'true' if qualify else 'false'}")
    print(f"reason={reason}")
    if not qualify:
        # The run still ends green because every lane is skipped; say so explicitly.
        print(f"summary=plan-only: {reason} (no lane ran; nothing was qualified)")
    # The range this run will test; promotion moves test, so record it first.
    print(f"previous_test={test}")
    return 0


def scoped_tickets(args, sha: str, previous: str, tickets: list) -> tuple:
    """Tickets of a red snapshot that no new failing test touches, plus the comment note.

    Normal marking still requires the baseline verdict. The advisory
    partial-receipts mode scopes reported failures only; missing lanes are
    neither green nor evidence of a failure in a particular ticket. Positive
    named acceptance evidence is checked separately by reconcile.
    """
    lanes = parse_lanes(args.lane)
    if getattr(args, "partial_receipts", False):
        # Only used by the advisory closure sweep, which additionally requires
        # positive named acceptance evidence. Never used to mark or promote.
        if not args.run_id or not args.evidence_dir:
            raise PromoteError("partial receipt scoping requires exact-run evidence")
        jobs = run_jobs(args.repo, args.run_id)
        reports = load_junit(jobs, sha, args.evidence_dir)
        ids = {test for failures in reports.values() if failures for test in failures}
        browser = Path(args.evidence_dir) / f"browser-journeys-{sha}" / "browser-journeys.xml"
        if browser.is_file():
            try:
                ids.update(qb.junit_failures(browser.read_bytes()))
            except (OSError, qb.BaselineError) as exc:
                raise PromoteError("unreadable browser failure scope") from exc
        return scope_reported_failures(sha, previous, tickets, sorted(ids)), "partial receipt scoping"
    if qualified(lanes):
        return tickets, ""
    test = remote_tip(TEST)
    if test is None:
        raise PromoteError("the test branch does not exist; the owner must seed it")
    verdict = judge(args, sha, test, lanes)
    if verdict.ok:
        return tickets, ""
    hard = [r for r in verdict.reasons if r not in verdict.soft and "not in the baseline" not in r]
    if hard:
        raise PromoteError("scoped marking refused: " + "; ".join(hard))
    ids = sorted({i for found in verdict.new.values() for i in found})
    clear = scope_reported_failures(sha, previous, tickets, ids)
    for reason in verdict.soft:
        print(f"::warning::unattributed red, not scoped to any ticket: {reason}")
    return clear, f"{len(ids)} new failing test(s) elsewhere keep the snapshot red"


def scope_reported_failures(sha: str, previous: str, tickets: list, ids: list) -> list:
    names = git("ls-tree", "-r", "--name-only", sha, "--", "src", "scripts")
    known = frozenset(Path(n).stem for n in names.splitlines() if n.endswith(".py"))
    hit = scope.implicated(ids, lambda path: read_at(sha, path), known=known)
    raw = git("log", "--no-merges", "--name-only", "--format=%x1e%B%x1f", f"{previous}..{sha}")
    clear, held = scope.split_tickets(scope.parse_log(raw), covered_tickets, hit)
    clear = [n for n in clear if n in set(tickets)]
    print(f"scoped: {len(ids)} reported failing test id(s); held {len(held)} ticket(s): "
          + (" ".join(f"#{n}" for n in held) or "none") + f"; clear {len(clear)}")
    return clear


def cmd_mark(args) -> int:
    """Comment once on each open ticket the green range covered. Never fatal per ticket."""
    sha, previous, repo = _check_sha(args.sha), _check_sha(args.previous), args.repo
    if not is_ancestor(previous, sha):
        raise PromoteError("previous test is not an ancestor of the tested commit")
    if previous == sha:
        print("nothing to mark: the range is empty")
        return NOTHING
    version = version_label(git("show", f"{sha}:src/version.py"))
    tickets = covered_tickets(git("log", "--no-merges", "--format=%B", f"{previous}..{sha}"))
    note = ""
    if args.scoped:
        tickets, note = scoped_tickets(args, sha, previous, tickets)
        if not tickets:
            return NOTHING
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                          time.gmtime(time.time() - MARK_LOOKBACK_DAYS * 86400))
    marked, skipped, failed, overflow = [], 0, [], []
    # Read-only preflight is bounded; mutation and output remain serial.
    # Do not prefetch beyond the remaining write budget.
    def preflight(number):
        try:
            issue = api(f"repos/{repo}/issues/{number}", ok_missing=True)
            if not issue or "pull_request" in issue or issue.get("state") != "open":
                return False, None
            comments = api(f"repos/{repo}/issues/{number}/comments?per_page=100&since={since}")
            marker = tested_marker(number, sha)
            return not any(marker in str(c.get("body") or "") for c in comments or []), None
        except PromoteError as exc:
            return False, exc

    with ThreadPoolExecutor(max_workers=4) as readers:
        offset = 0
        while offset < len(tickets):
            remaining = args.limit - len(marked)
            if remaining <= 0:
                overflow.extend(tickets[offset:])
                break
            batch = tickets[offset:offset + min(4, remaining)]
            offset += len(batch)
            for number, (eligible, error) in zip(batch, readers.map(preflight, batch)):
                try:
                    if error is not None:
                        raise error
                    if not eligible:
                        skipped += 1
                        continue
                    if not args.dry_run:
                        api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": tested_comment(
                            issue=number, sha=sha, previous=previous, version=version, run_url=args.run_url,
                            known_red=args.known_red, scoped=note)})
                    marked.append(number)
                except PromoteError as exc:
                    failed.append(number)
                    print(f"::warning::could not mark #{number}: {exc}")
    print(f"{'would mark' if args.dry_run else 'marked'} {len(marked)} ticket(s) tested at {sha[:12]} ({version}): "
          + (" ".join(f"#{n}" for n in marked) or "none"))
    print(f"skipped {skipped} closed, pull-request or already-marked reference(s)")
    if overflow:
        print(f"::warning::{len(overflow)} ticket(s) over the {args.limit}-per-run limit were not "
              "marked: " + " ".join(f"#{n}" for n in overflow))
    return 1 if failed else 0


def cmd_held(args) -> int:
    """Tickets the snapshot's closure sweep must not close: those a new failing test touches.

    By default use the conservative marking verdict. With partial receipts,
    scope known failures; require positive acceptance evidence in the subsequent
    closure sweep. Unidentifiable reported failures still hold all tickets.
    Writes nothing to GitHub.
    """
    sha, previous = _check_sha(args.sha), _check_sha(args.previous)
    if not is_ancestor(previous, sha):
        raise PromoteError("previous test is not an ancestor of the tested commit")
    tickets = covered_tickets(git("log", "--no-merges", "--format=%B", f"{previous}..{sha}"))
    try:
        clear, _note = scoped_tickets(args, sha, previous, tickets)
    except PromoteError as exc:
        print(f"::warning::closure held for every ticket: {exc}")
        held = "all"
    else:
        held = ",".join(str(n) for n in sorted(set(tickets) - set(clear)))
    print(f"held={held}")
    set_output(held=held)
    return 0


def record_decision(args, sha: str, version: str, test: str, previous_version: str) -> "cycle.Decision":
    """Record the previous test tip and candidate decision BEFORE any ref moves."""
    store = cycle.DecisionStore(args.decision_store) if args.decision_store else cycle.MemoryStore()
    decision, reason = cycle.prepare(cycle.decide(sha, version, test, previous_version),
                                     parse_lanes(args.build), store)
    if decision is None:
        raise PromoteError(f"{reason}; test is unchanged at {test[:12]}")
    return decision


def finish_cycle(args, decision: "cycle.Decision", refs=None) -> "cycle.Outcome":
    """test names the SHA: create any MAJOR candidate, then release the reservation.

    A conflicting candidate ref raises, so admission stays closed until recovery.
    """
    refs = refs or cycle.GithubRefs(args.repo, api)

    def release(sha: str) -> Optional[int]:
        if not args.promotion_state:
            return None
        return pstate.PromotionState(pstate.FileStore(args.promotion_state)).release(sha).resolved_ticket

    outcome = cycle.complete(decision, refs, release)
    if not outcome.confirmed:
        raise PromoteError(f"{outcome.reason}; recovery is required before admission reopens")
    set_output(candidate_created=bool(outcome.candidate), resolved_ticket=outcome.resolved_ticket or "")
    if outcome.candidate:
        print(f"candidate {outcome.candidate} confirmed at {decision.sha[:12]}")
    return outcome


def cmd_promote(args) -> int:
    sha, repo = _check_sha(args.sha), args.repo
    lanes = parse_lanes(args.lane)
    if not qualified(lanes) and (args.strict or args.run_id is None or not args.evidence_dir
                                 or any(r not in ("success", "failure") for r in lanes.values())):
        raise PromoteError("not every lane ran and passed; refusing to promote")
    develop, test = remote_tip(DEVELOP), remote_tip(TEST)
    if develop is None:
        raise PromoteError("develop does not exist")
    if not promotable(sha, develop, test, is_ancestor):
        print(f"nothing to promote: test already contains {sha}")
        set_output(promoted=False, known_red=0)
        recorded = cycle.DecisionStore(args.decision_store).get(sha) if args.decision_store else None
        if recorded:  # replay: finish a candidate or release interrupted after test moved
            finish_cycle(args, recorded)
        return NOTHING
    assert test is not None
    known_red, failing = 0, {}
    if not qualified(lanes):
        verdict = judge(args, sha, test, lanes)
        if not verdict.ok:
            for reason in verdict.reasons:
                print(f"blocked: {reason}")
            set_output(promoted=False, known_red=0)
            return BLOCKED
        known_red, failing = verdict.known_red, verdict.failing
        print(f"baseline-relative: no new failures; {known_red} known-red test id(s) remain")
    version = version_label(git("show", f"{sha}:src/version.py"))
    previous_version = version_label(git("show", f"{test}:src/version.py"))
    decision = record_decision(args, sha, version, test, previous_version)
    subjects = git("log", "--first-parent", "--format=%s", f"-n{JOURNAL_LIMIT}", f"{test}..{sha}").splitlines()
    total = int(git("rev-list", "--first-parent", "--count", f"{test}..{sha}"))
    body = pr_body(sha=sha, previous=test, version=version, previous_version=previous_version,
                   subjects=subjects, total=total, run_url=args.run_url, lanes=lanes,
                   known_red=known_red)

    # 1. Pin the evidence: a branch at the exact tested commit, and its PR.
    branch = promote_branch(sha)
    owner = repo.split("/")[0]
    if api(f"repos/{repo}/git/refs", "POST",
           {"ref": f"refs/heads/{branch}", "sha": sha}, ok_missing=True) is None:
        existing = api(f"repos/{repo}/git/ref/heads/{branch}")
        if existing["object"]["sha"] != sha:
            raise PromoteError(f"{branch} exists at a different commit")
    opened = api(f"repos/{repo}/pulls?state=open&base={TEST}&head={owner}:{branch}")
    if opened:
        pull = opened[0]
    else:
        try:
            pull = api(f"repos/{repo}/pulls", "POST", {
                "title": pr_title(version, sha), "body": body, "head": branch, "base": TEST})
        except PromoteError as exc:
            # The pinned branch needs contents write; the promotion record needs a
            # pull-request permission as well. Name that remedy and say plainly that
            # test did not move, so a refusal is not mistaken for a red snapshot.
            raise PromoteError(
                f"the promotion PR was refused ({exc}); the pushing token (SC_PATCH_TOKEN in CI) "
                "needs 'Pull requests: read and write' in addition to branch contents access; "
                f"test is unchanged at {test[:12]}") from exc
    number = pull["number"]
    if pull["head"]["sha"] != sha or pull["base"]["ref"] != TEST:
        raise PromoteError(f"PR #{number} does not pin the tested commit")

    # 2. Atomic, non-forced fast-forward. GitHub rejects it if test moved.
    api(f"repos/{repo}/git/refs/heads/{TEST}", "PATCH", {"sha": sha, "force": False})
    if api(f"repos/{repo}/git/ref/heads/{TEST}")["object"]["sha"] != sha:
        raise PromoteError("test does not name the tested commit after the update")
    print(f"test fast-forwarded {test[:12]} -> {sha[:12]} ({version}); PR #{number}")
    set_output(promoted=True, known_red=known_red)
    try:  # a marker failure never undoes a promotion that already happened
        print(f"{passes_branch(version)}: {mark_passed(repo, version, sha)}")
    except (PromoteError, KeyError) as exc:
        print(f"::warning::promotion succeeded but the passes marker was not created: {exc}")
    finish_cycle(args, decision)
    if args.baseline_out:
        # The shrunken baseline for the next cycle: exactly this snapshot's failing set.
        Path(args.baseline_out).write_text(qb.render_baseline(sha, failing), encoding="utf-8")
    if args.baseline_pr:
        try:
            number_pr = baseline_update_pr(repo, sha, failing)
            print(f"baseline PR #{number_pr}" if number_pr else "baseline unchanged or not seeded")
        except (PromoteError, qb.BaselineError, KeyError) as exc:
            print(f"::warning::promotion succeeded but the baseline PR was not opened: {exc}")

    # 3. Bookkeeping. test is already correct; failures here are reported, not fatal.
    try:
        merged = False
        for _ in range(args.merge_wait):
            if api(f"repos/{repo}/pulls/{number}").get("merged"):
                merged = True
                break
            time.sleep(2)
        if not merged:
            api(f"repos/{repo}/issues/{number}/comments", "POST", {
                "body": f"`test` was fast-forwarded to `{sha}`; GitHub did not record the merge in time."})
            api(f"repos/{repo}/pulls/{number}", "PATCH", {"state": "closed"})
        api(f"repos/{repo}/git/refs/heads/{branch}", "DELETE", ok_missing=True)
        for issue in _tracking_issues(repo):
            api(f"repos/{repo}/issues/{issue}/comments", "POST", {
                "body": f"`test` advanced to `{sha}` ({version}) via #{number}. Evidence: {args.run_url}"})
            api(f"repos/{repo}/issues/{issue}", "PATCH", {"state": "closed", "state_reason": "completed"})
    except PromoteError as exc:
        print(f"::warning::promotion succeeded but bookkeeping did not: {exc}")
    return 0


def cmd_seed(args) -> int:
    """Write a baseline file from a real run's JUnit. Reads only; never writes to GitHub."""
    sha = _check_sha(args.sha)
    jobs = qb.gating_jobs(run_jobs(args.repo, args.run_id))
    junit = load_junit(jobs, sha, args.evidence_dir)
    failing = {job: ids for job, ids in junit.items() if ids}
    # A seed records real complete qualification evidence, not a partial run.
    verdict = qb.evaluate(jobs, junit, failing)
    if not verdict.ok:
        raise PromoteError("cannot seed from incomplete qualification: " + "; ".join(verdict.reasons))
    Path(args.baseline_out).write_text(qb.render_baseline(sha, failing), encoding="utf-8")
    print(f"seeded {sum(map(len, failing.values()))} failing id(s) in {len(failing)} lane(s) -> {args.baseline_out}")
    return 0


def strict_red_report(args, sha: str, incomplete: list[str]) -> qb.Verdict:
    """Explain a strict refusal, without using diagnostics as acceptance evidence."""
    from release_qualification import macos_native_advisory

    reasons = ["strict mode: every required lane must pass", *incomplete]
    try:
        attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
        if type(args.run_id) is not int or args.run_id <= 0 or attempt <= 0:
            raise PromoteError("strict rejection run identity unavailable")
        endpoint = f"repos/{args.repo}/actions/runs/{args.run_id}"

        def check_identity():
            run = api(endpoint)
            if (not isinstance(run, dict) or run.get("id") != args.run_id
                    or run.get("head_sha") != sha or run.get("head_branch") != DEVELOP
                    or run.get("run_attempt") != attempt):
                raise PromoteError("strict rejection run identity mismatch")

        check_identity()
        jobs = strict_run_jobs(args.repo, args.run_id, attempt, sha)
        source = read_at(sha, "src/version.py")
        if source is None:
            raise PromoteError("strict rejection candidate version unavailable")
        advisory = macos_native_advisory(version_label(source).removeprefix("v"))
        details = qb.strict_required_failures(jobs, macos_advisory=advisory)
        required = set(qb.STRICT_RELEASE_JOBS)
        details.extend(f"{job}: {result}" for job, result in sorted(qb.gating_jobs(jobs).items())
                       if job not in required and result in ("failure", "cancelled", "timed_out"))
        check_identity()
        reasons.extend(details)
        if advisory:
            reasons.append("Native macOS qualification deferred under #4754; not a pass")
    except (KeyError, OSError, TypeError, ValueError, PromoteError):
        reasons.append("Exact-attempt job diagnostics unavailable or stale; see the linked run")
    return qb.Verdict(False, reasons)


def cmd_red(args) -> int:
    sha, repo = _check_sha(args.sha), args.repo
    lanes = parse_lanes(args.lane)
    if qualified(lanes):
        raise PromoteError("every lane passed; this is not a red run")
    test = remote_tip(TEST)
    if test is None:
        raise PromoteError("the test branch does not exist; the owner must seed it")
    if is_ancestor(sha, test):
        print("superseded red candidate: test already contains this SHA")
        return 0
    behind = int(git("rev-list", "--first-parent", "--count", f"{test}..{sha}"))
    incomplete = [f"{name}: {result}; no qualification evidence"
                  for name, result in sorted(lanes.items())
                  if result not in ("success", "failure")]
    if args.strict:
        verdict = strict_red_report(args, sha, incomplete)
    elif incomplete:
        verdict = qb.Verdict(False, incomplete)
    else:
        verdict = judge(args, sha, test, lanes) if args.run_id is not None and args.evidence_dir else None
    body = issue_body(sha=sha, test=test, behind=behind, run_url=args.run_url, lanes=lanes,
                      new_failures=verdict.new if verdict else None,
                      reasons=verdict.reasons if verdict else None)
    issues = _tracking_issues(repo)
    if not issues:
        created = api(f"repos/{repo}/issues", "POST",
                      {"title": ISSUE_TITLE, "body": body, "labels": [LABEL]})
        print(f"opened tracking issue #{created['number']}")
    else:
        previous = api(f"repos/{repo}/issues/{issues[0]}")
        match = re.search(r"(?m)^- Failing commit: `([0-9a-f]{40})`$", previous.get("body") or "")
        if match and match[1] != sha and is_ancestor(sha, match[1]):
            print("superseded red candidate: a newer blocker is already recorded")
            return 0
        api(f"repos/{repo}/issues/{issues[0]}", "PATCH", {"body": body})
        print(f"updated tracking issue #{issues[0]}")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("plan", cmd_plan), ("seed", cmd_seed), ("promote", cmd_promote), ("red", cmd_red),
                          ("mark", cmd_mark), ("held", cmd_held), ("early-rejection", cmd_early_rejection)):
        command = sub.add_parser(name)
        command.add_argument("--sha", required=True)
        command.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", REPOSITORY))
        if name == "plan":
            command.add_argument("--cadence", action="store_true",
                                 help="enforce exact-SHA automatic admission and bounded retry")
            command.add_argument("--guard-active", action="store_true")
            command.add_argument("--recovery-from", type=int)
        elif name == "early-rejection":
            command.add_argument("--run-id", type=int, required=True)
            command.add_argument("--evidence-dir", required=True)
            command.add_argument("--strict", action="store_true")
        elif name not in ("seed", "held"):
            command.add_argument("--run-url", required=True)
        if name in ("promote", "red", "mark", "held"):
            command.add_argument("--lane", action="append", default=[], metavar="NAME=RESULT")
            command.add_argument("--run-id", type=int, help="Actions run whose jobs are judged")
            command.add_argument("--evidence-dir", help="downloaded per-lane JUnit artefacts")
            command.add_argument("--strict", action="store_true",
                                 help="all-green only: use once the baseline reaches zero")
            command.add_argument("--seed-baseline", action="store_true",
                                 help="owner-invoked: when test has no baseline, trust the snapshot's file")
        if name == "promote":
            command.add_argument("--merge-wait", type=int, default=30, help="polls, 2 s apart")
            command.add_argument("--baseline-pr", action="store_true",
                                 help="after promoting, open a develop PR shrinking docs/test-baseline.json")
            command.add_argument("--baseline-out", help="write the next baseline JSON here after promoting")
            command.add_argument("--build", action="append", default=[], metavar="NAME=RESULT",
                                 help="required build result; a SemVer MAJOR needs every one to succeed")
            command.add_argument("--decision-store", help="durable JSON of promotion decisions, for replay")
            command.add_argument("--promotion-state", help="promotion_state file to release once confirmed")
        if name == "seed":
            command.add_argument("--run-id", type=int, required=True, help="the Actions run whose JUnit is read")
            command.add_argument("--evidence-dir", required=True, help="gh run download target")
            command.add_argument("--baseline-out", required=True, help="e.g. docs/test-baseline.json")
        if name == "held":
            command.add_argument("--partial-receipts", action="store_true",
                                 help="advisory closure only: scope reported failures; require positive named tests")
            command.add_argument("--from", dest="previous", required=True,
                                 help="the test tip before this run promoted")
        if name == "mark":
            command.add_argument("--scoped", action="store_true",
                                 help="red snapshot: mark only tickets no new failing test touches")
            command.add_argument("--from", dest="previous", required=True,
                                 help="the test tip before this run promoted")
            command.add_argument("--limit", type=int, default=MARK_LIMIT)
            command.add_argument("--dry-run", action="store_true",
                                 help="read tickets and list who would be commented; write nothing")
            command.add_argument("--known-red", type=int, default=0,
                                 help="known-red test ids remaining in the promoted baseline")
        command.set_defaults(handler=handler)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except PromoteError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
