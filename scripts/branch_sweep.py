#!/usr/bin/env python3
"""Classify and sweep orphaned remote branches (#7062).

``agent.py prune``/``tidy`` only ever delete LOCAL ticket branches, and serial
integration rewrites patches, so remote heads whose work already landed stay
behind and stranded work hides among them. This tool reads every remote head
against the base branch and says which are safe to delete and which hold work
that still needs rescuing.

Kinds (first match wins):

* ``protected``     develop/main/test/release and friends: never touched.
* ``merged``        tip is an ancestor of the base: delete-safe.
* ``applied``       every patch is already upstream by patch id: delete-safe.
* ``residue``       only automation commits (version bumps, merges) differ:
                    delete-safe, no authored work.
* ``live``          an open PR names it, or it moved within the grace period.
* ``stale-unique``  authored patches missing upstream, older than the TTL, no
                    open PR: stranded work, listed for rescue, NEVER deleted.
* ``fresh-unique``  authored patches missing upstream, still inside the TTL.

``delete`` removes only delete-safe heads and pins each removal to the SHA that
was classified (``--force-with-lease``), so a branch pushed to in between
survives. Nothing here touches the base branch or any worktree.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import asdict, dataclass

PROTECTED = ("develop", "main", "test", "release/", "backup", "owner-wip", "HEAD")
RESIDUE_PREFIXES = ("chore(version)", "chore(integration)", "Merge ", "merge:")
SAFE = ("merged", "applied", "residue")
DEFAULT_TTL_DAYS = 7.0
DEFAULT_GRACE_HOURS = 6.0


@dataclass(frozen=True)
class Verdict:
    branch: str
    sha: str
    kind: str
    age_days: float
    unique_commits: int
    reason: str


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, "--literal-pathspecs", *args],
                          capture_output=True, text=True)


def _out(repo: str, *args: str) -> str:
    proc = _git(repo, *args)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def remote_heads(repo: str, remote: str = "origin") -> dict[str, str]:
    """Map short branch name -> sha for every head on *remote* (as fetched)."""
    rows = _out(repo, "for-each-ref", "--format=%(refname)\t%(objectname)",
                f"refs/remotes/{remote}/").splitlines()
    heads: dict[str, str] = {}
    for row in rows:
        ref, _, sha = row.partition("\t")
        name = ref.removeprefix(f"refs/remotes/{remote}/")  # full name: short form of origin/HEAD is "origin"
        if name and sha:
            heads[name] = sha
    return heads


def is_protected(name: str) -> bool:
    return name == "HEAD" or name.startswith(PROTECTED)


def classify(repo: str, name: str, sha: str, *, base: str = "origin/develop",
             open_pr_branches: frozenset[str] = frozenset(), now: float | None = None,
             ttl_days: float = DEFAULT_TTL_DAYS,
             grace_hours: float = DEFAULT_GRACE_HOURS) -> Verdict:
    now = time.time() if now is None else now
    stamp = _out(repo, "log", "-1", "--format=%ct", sha)
    age = max(0.0, (now - int(stamp)) / 86400) if stamp.isdigit() else 0.0

    def v(kind: str, reason: str, n: int = 0) -> Verdict:
        return Verdict(name, sha, kind, round(age, 2), n, reason)

    if is_protected(name):
        return v("protected", "reserved branch name")
    if _git(repo, "merge-base", "--is-ancestor", sha, base).returncode == 0:
        return v("merged", "tip is an ancestor of the base")
    cherry = _git(repo, "cherry", base, sha)
    if cherry.returncode != 0:
        return v("live", "unreadable history; preserved")
    lines = cherry.stdout.splitlines()
    missing = [ln[2:] for ln in lines if ln.startswith("+ ")]
    if not missing:
        return v("applied", "every patch is already upstream under another id")
    subjects = [_out(repo, "log", "-1", "--format=%s", c) for c in missing]
    authored = [s for s in subjects if not s.startswith(RESIDUE_PREFIXES)]
    if not authored:
        return v("residue", "only version-bump or merge commits differ", len(missing))
    if name in open_pr_branches:
        return v("live", "an open pull request names this branch", len(authored))
    if age * 24 < grace_hours:
        return v("live", "moved within the grace period", len(authored))
    if age < ttl_days:
        return v("fresh-unique", "authored patches not upstream; inside TTL", len(authored))
    return v("stale-unique", "authored patches not upstream, no open PR, past TTL",
             len(authored))


def sweep(repo: str, *, remote: str = "origin", base: str = "origin/develop",
          open_pr_branches: frozenset[str] = frozenset(), now: float | None = None,
          ttl_days: float = DEFAULT_TTL_DAYS,
          grace_hours: float = DEFAULT_GRACE_HOURS) -> list[Verdict]:
    return [classify(repo, n, s, base=base, open_pr_branches=open_pr_branches, now=now,
                     ttl_days=ttl_days, grace_hours=grace_hours)
            for n, s in sorted(remote_heads(repo, remote).items())]


def stats(verdicts: list[Verdict]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for kind in ("merged", "applied", "residue", "live", "fresh-unique", "stale-unique",
                 "protected"):
        ages = sorted(x.age_days for x in verdicts if x.kind == kind)
        if ages:
            out[kind] = {"count": len(ages), "median_age_days": ages[len(ages) // 2],
                         "max_age_days": ages[-1],
                         "unique_commits": sum(x.unique_commits for x in verdicts
                                               if x.kind == kind)}
    return out


def delete(repo: str, verdicts: list[Verdict], *, remote: str = "origin",
           apply: bool = False) -> list[str]:
    """Remove delete-safe heads; return the names removed (or that would be)."""
    done: list[str] = []
    for x in verdicts:
        if x.kind not in SAFE:
            continue
        if apply:
            proc = _git(repo, "push", remote, f"--force-with-lease=refs/heads/{x.branch}:{x.sha}",
                        f":refs/heads/{x.branch}")
            if proc.returncode != 0:
                continue  # tip moved or ref gone: leave it for the next sweep
        done.append(x.branch)
    return done


def open_pr_heads() -> frozenset[str]:
    """Branch names with an open PR, via gh; empty set if gh is unavailable."""
    try:
        proc = subprocess.run(["gh", "pr", "list", "--state", "open", "--limit", "500",
                               "--json", "headRefName", "--jq", ".[].headRefName"],
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(proc.stdout.split()) if proc.returncode == 0 else frozenset()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("command", choices=("report", "delete"))
    p.add_argument("--repo", default=".")
    p.add_argument("--remote", default="origin")
    p.add_argument("--base", default="origin/develop")
    p.add_argument("--ttl-days", type=float, default=DEFAULT_TTL_DAYS)
    p.add_argument("--apply", action="store_true", help="delete for real (default: dry run)")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    if subprocess.run(["git", "-C", a.repo, "fetch", "-q", "--prune", a.remote]).returncode:
        print("fetch failed; refusing to classify stale refs", file=sys.stderr)
        return 2
    verdicts = sweep(a.repo, remote=a.remote, base=a.base, open_pr_branches=open_pr_heads(),
                     ttl_days=a.ttl_days)
    if a.command == "delete":
        names = delete(a.repo, verdicts, remote=a.remote, apply=a.apply)
        print(f"{'deleted' if a.apply else 'would delete'} {len(names)} landed branch(es)")
        for n in names:
            print(f"  {n}")
        return 0
    if a.json:
        print(json.dumps({"stats": stats(verdicts), "branches": [asdict(x) for x in verdicts]},
                         indent=2))
        return 0
    for kind, s in stats(verdicts).items():
        print(f"{kind:13} {int(s['count']):4}  median {s['median_age_days']:.1f}d  "
              f"max {s['max_age_days']:.1f}d  unique commits {int(s['unique_commits'])}")
    for x in verdicts:
        if x.kind == "stale-unique":
            print(f"RESCUE {x.branch} ({x.unique_commits} commit(s), {x.age_days:.1f}d)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
