#!/usr/bin/env python3
"""Choose the settled develop snapshot that qualification should pin.

``develop`` moves every few minutes and is red whenever an unreviewed ratchet
slips in, so qualifying its tip means qualifying a moving, usually red target.
This picks the NEWEST first-parent develop commit that is a descendant of ``test``
and whose cheap per-push gate ("Static ratchets", see docs/PROMOTION_SHIELD.md)
passed. A snapshot chosen this way is immutable: qualification is dispatched on a
``candidate/<version>-<sha12>`` ref at that commit, so later develop commits cannot
change what is being tested, and ``test`` still fast-forwards to a develop prefix.

    settled_candidate.py choose [--repo R] [--probe N]   # prints candidate=SHA lines

Probing is bounded (newest first, stop at the first pass) so it spends a handful of
API calls even when develop is thousands of commits ahead. Pure selection lives in
:func:`choose` so it is tested without git or the network.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import re
import subprocess
import sys
from typing import Callable, Optional, Sequence

REPOSITORY = "gmanldn/smoothcast"
GATE = "Static ratchets"          # check-run name written by .github/workflows/static-ratchets.yml
PROBE_LIMIT = 12
PASS = "success"
_SHA = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"\d+\.\d+\.\d+")


class CandidateError(Exception):
    """Refused: bad input or an unsafe choice."""


@dataclass(frozen=True)
class Choice:
    sha: Optional[str]
    reason: str
    probed: int
    skipped_red: tuple[str, ...] = ()


def choose(newest_first: Sequence[str], gate: Callable[[str], Optional[str]], *,
           probe: int = PROBE_LIMIT) -> Choice:
    """Pick the newest commit whose gate passed. Pure and bounded.

    ``newest_first`` are first-parent develop commits strictly after ``test``.
    ``gate(sha)`` returns the gate conclusion, or None when it has not run (queued,
    missing, or the commit predates the gate): both are never a pass.
    """
    if probe < 1:
        raise CandidateError("probe limit must be positive")
    if not newest_first:
        return Choice(None, "test already contains every develop commit", 0)
    for sha in newest_first:
        if not _SHA.fullmatch(sha):
            raise CandidateError(f"not a full commit id: {sha!r}")
    if len(set(newest_first)) != len(newest_first):
        raise CandidateError("duplicate commit in the range")
    red: list[str] = []
    probed = 0
    for sha in newest_first[:probe]:
        probed += 1
        result = gate(sha)
        if result == PASS:
            return Choice(sha, "newest develop commit whose static gate passed", probed, tuple(red))
        red.append(sha)
    return Choice(None, f"no commit among the newest {probed} passed the static gate", probed, tuple(red))


def branch_name(version: str, sha: str) -> str:
    """The CI-owned ref qualification is dispatched on; immutable per snapshot."""
    if not _VERSION.fullmatch(version):
        raise CandidateError(f"not a x.y.z version: {version!r}")
    if not _SHA.fullmatch(sha):
        raise CandidateError(f"not a full commit id: {sha!r}")
    return f"candidate/{version}-{sha[:12]}"


def passes_ref(version: str) -> str:
    """Marker ref for a snapshot that passed qualification (never for a red one)."""
    if not _VERSION.fullmatch(version):
        raise CandidateError(f"not a x.y.z version: {version!r}")
    return f"{version}_PASSES_TESTS"


def version_of(source: str) -> str:
    """x.y.z from the text of src/version.py at a snapshot (MAJOR/MINOR/PATCH)."""
    found = {}
    for name in ("MAJOR", "MINOR", "PATCH"):
        match = re.search(rf"^{name}\s*=\s*(\d+)\s*$", source, re.MULTILINE)
        if not match:
            raise CandidateError(f"version source has no {name}")
        found[name] = match.group(1)
    return f"{found['MAJOR']}.{found['MINOR']}.{found['PATCH']}"


def publish_plan(sha: str, develop_first_parent: Sequence[str], test_ancestor_of_sha: bool,
                 version: str) -> str:
    """The branch to create for ``sha``, or a refusal. Pure.

    The snapshot must be a first-parent develop commit strictly after ``test`` and
    ``test`` must be its ancestor, so qualification can only fast-forward ``test``.
    """
    if sha not in develop_first_parent:
        raise CandidateError("snapshot is not a first-parent develop commit after test")
    if not test_ancestor_of_sha:
        raise CandidateError("test is not an ancestor of the snapshot; refusing")
    return branch_name(version, sha)


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise CandidateError(f"git {' '.join(args)} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def _gh_gate(repo: str) -> Callable[[str], Optional[str]]:
    def gate(sha: str) -> Optional[str]:
        done = subprocess.run(
            ["gh", "api", f"repos/{repo}/commits/{sha}/check-runs?check_name={GATE.replace(' ', '%20')}"],
            capture_output=True, text=True, timeout=60)
        if done.returncode:
            return None                      # an unreadable gate is never a pass
        try:
            runs = json.loads(done.stdout).get("check_runs", [])
        except ValueError:
            return None
        done_runs = [r for r in runs if r.get("status") == "completed"]
        if not done_runs:
            return None
        # Several attempts may exist: the newest decides, a stale pass never outvotes it.
        newest = max(done_runs, key=lambda r: r.get("completed_at") or "")
        return newest.get("conclusion")
    return gate


def cmd_choose(args: argparse.Namespace) -> int:
    test = _git("rev-parse", "origin/test").strip()
    develop = _git("rev-parse", "origin/develop").strip()
    rows = _git("rev-list", "--first-parent", f"{test}..{develop}").split()
    result = choose(rows, _gh_gate(args.repo), probe=args.probe)
    print(f"candidate={result.sha or ''}")
    print(f"reason={result.reason}")
    print(f"probed={result.probed}")
    print(f"behind={len(rows)}")
    return 0 if result.sha else 10


def cmd_publish(args: argparse.Namespace) -> int:
    """Create the immutable candidate branch (create-only: never moves or force-pushes)."""
    test = _git("rev-parse", "origin/test").strip()
    develop = _git("rev-parse", "origin/develop").strip()
    rows = _git("rev-list", "--first-parent", f"{test}..{develop}").split()
    sha = args.sha
    if sha is None:
        sha = choose(rows, _gh_gate(args.repo), probe=args.probe).sha
        if sha is None:
            print("refused: no settled snapshot", file=sys.stderr)
            return 10
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", test, sha]).returncode == 0
    version = version_of(_git("show", f"{sha}:src/version.py"))
    name = publish_plan(sha, rows, ancestor, version)
    print(f"candidate={sha}\nbranch={name}")
    if args.dry_run:
        return 0
    _git("push", "origin", f"{sha}:refs/heads/{name}")   # fails if it already exists at another commit
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    pick = sub.add_parser("choose")
    pick.add_argument("--repo", default=REPOSITORY)
    pick.add_argument("--probe", type=int, default=PROBE_LIMIT)
    pick.set_defaults(func=cmd_choose)
    pub = sub.add_parser("publish")
    pub.add_argument("--repo", default=REPOSITORY)
    pub.add_argument("--probe", type=int, default=PROBE_LIMIT)
    pub.add_argument("--sha", help="owner-chosen snapshot (bootstrap, before the gate has history)")
    pub.add_argument("--dry-run", action="store_true")
    pub.set_defaults(func=cmd_publish)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except CandidateError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
