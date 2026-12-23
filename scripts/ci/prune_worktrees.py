#!/usr/bin/env python3
"""Reclaim agent ticket worktrees whose work is merged or whose PR is closed (#2342).

Dry run unless ``--apply``. A worktree is removable only when ALL hold:
  * it is an agent.py ticket worktree (``smoothcast-issue-<n>-*``), not the owner
    checkout, not the current directory, not Kilo/Claude/manual;
  * its tree is clean (``git status --porcelain`` empty, untracked files included);
  * no live lease on its issue (unknown lease state keeps everything);
  * its exact HEAD is proven safe: reachable from ``origin/develop``, or the
    head of a MERGED/CLOSED PR (so the commits survive on GitHub);
  * nothing else still uses it: proven test processes running out of it are
    stopped first, any other user keeps it (``worktree_reaper``, #3640).
Anything else (dirty, unpushed, unmerged, leased) is kept and reported.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worktree_reaper

REMOVABLE = ("merged", "merged-pr", "closed-pr")
IN_USE = "a process still uses it"


def _run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)


def worktrees(root: Path) -> list[Path]:
    out = _run(root, "worktree", "list", "--porcelain").stdout
    return [Path(line.split(" ", 1)[1]) for line in out.splitlines() if line.startswith("worktree ")]


def pr_index(root: Path, limit: int = 1000) -> dict[tuple[str, str], str]:
    """(branch, head oid) -> 'MERGED'|'CLOSED' for same-repo PRs to develop."""
    try:
        out = subprocess.run(["gh", "pr", "list", "--state", "all", "-L", str(limit), "--json",
                              "headRefName,headRefOid,state,baseRefName"],
                             cwd=root, capture_output=True, text=True, timeout=120)
        rows = json.loads(out.stdout or "[]") if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    return {(r["headRefName"], r["headRefOid"]): r["state"] for r in rows
            if isinstance(r, dict) and r.get("baseRefName") == "develop"
            and r.get("state") in ("MERGED", "CLOSED")}


def classify(root: Path, path: Path, *, here: Path, owner: Path, live: set[int] | None,
             prs: dict[tuple[str, str], str], remote: str = "origin/develop") -> tuple[str, str]:
    """Return (verdict, reason); only verdicts in REMOVABLE may be deleted."""
    match = re.fullmatch(r"smoothcast-issue-(\d+)-.*", path.name)
    resolved = path.resolve()
    if not match or resolved in {here, owner} or not (path / ".git").exists():
        return "keep", "not an agent ticket worktree, or current/owner"
    if live is None or int(match.group(1)) in live:
        return "keep", "leased or lease state unknown"
    if _run(path, "status", "--porcelain").stdout.strip():
        return "keep", "dirty"
    head = _run(path, "rev-parse", "HEAD").stdout.strip()
    branch = _run(path, "branch", "--show-current").stdout.strip()
    if not head:
        return "keep", "no HEAD"
    if _run(root, "merge-base", "--is-ancestor", head, remote).returncode == 0:
        return "merged", "HEAD on develop"
    state = prs.get((branch, head))
    if state == "MERGED":
        return "merged-pr", "PR merged at this exact head"
    if state == "CLOSED":
        return "closed-pr", "PR closed; commits kept on the PR head ref"
    return "keep", "unmerged or unpushed commits"


def prune(root: Path, *, apply: bool, here: Path, live: set[int] | None) -> list[tuple[str, str, str]]:
    _run(root, "fetch", "-q", "origin", "develop")
    owner = worktrees(root)[0].resolve()
    prs = pr_index(root)
    report = []
    for path in worktrees(root)[1:]:
        verdict, reason = classify(root, path, here=here, owner=owner, live=live, prs=prs)
        if verdict in REMOVABLE:
            reaped = worktree_reaper.reap_under(path, dry_run=not apply)
            for note in reaped.lines(dry_run=not apply):
                print(note)
            if reaped.blocking:
                verdict, reason = "keep", IN_USE
        if verdict in REMOVABLE and apply:
            done = _run(root, "worktree", "remove", str(path))  # never --force
            if done.returncode:
                verdict, reason = "keep", "git refused removal"
        report.append((str(path), verdict, reason))
    if apply:
        _run(root, "worktree", "prune")
    return report


def live_issues(agent_module) -> set[int] | None:
    try:
        claims = agent_module.active_claims(
            agent_module.parse_events(agent_module.recent_comments()), agent_module.utcnow())
        return {int(c["issue"]) for c in claims}
    except Exception:  # unknown lease state keeps everything
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="remove (default: dry run)")
    args = parser.parse_args(argv)
    scripts = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(scripts))
    import agent  # read-only use of its lease helpers
    root = Path(agent.ROOT)
    report = prune(root, apply=args.apply, here=Path.cwd().resolve(), live=live_issues(agent))
    gone = [r for r in report if r[1] in REMOVABLE]
    for path, verdict, reason in report:
        if verdict in REMOVABLE or reason in ("dirty", "unmerged or unpushed commits", IN_USE):
            print(f"{'removed' if args.apply else 'would remove'}" if verdict in REMOVABLE else "kept",
                  Path(path).name, f"[{verdict if verdict in REMOVABLE else reason}]")
    print(f"{len(gone)} of {len(report)} worktrees {'removed' if args.apply else 'removable (dry run)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
