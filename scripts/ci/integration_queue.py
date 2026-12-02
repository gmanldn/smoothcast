#!/usr/bin/env python3
"""Single-writer, opt-in SmoothCast ticket integration. Never executes PR code."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from check_pr_identity import validate
from ship_patch import MARKER, VERSION_PATH, shipment_source

REPO = "gmanldn/smoothcast"
LABEL = "sc-integration-ready"
SUBJECT = f"chore(version): advance shipment PATCH {MARKER}"
SHA = re.compile(r"[0-9a-f]{40}")
BRANCH = re.compile(r"sc/issue-[1-9][0-9]*-[a-zA-Z0-9._-]+")
FIELDS = "number,headRefName,headRefOid,baseRefName,isCrossRepository,isDraft,state,labels,autoMergeRequest"


class Refused(RuntimeError):
    pass


def run(*args, env=None, data=None):
    result = subprocess.run(args, input=data, text=True, capture_output=True,
                            env=env, timeout=45, check=False)
    if result.returncode:
        raise Refused(f"{args[0]} {args[1]} failed ({result.returncode}): "
                      + (result.stderr or result.stdout).strip()[:240])
    return result.stdout.strip()


def git(*args, **kwargs):
    return run("git", "-c", "core.hooksPath=/dev/null", *args, **kwargs)


def ancestor(a, b):
    result = subprocess.run(["git", "merge-base", "--is-ancestor", a, b],
                            capture_output=True, timeout=15, check=False)
    if result.returncode not in (0, 1):
        raise Refused("cannot establish Git ancestry")
    return result.returncode == 0


def identity(sha):
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise Refused("expected full immutable SHA")
    return sha


def commit_tree(tree, parents, message):
    stamp = max(int(git("show", "-s", "--format=%ct", p)) for p in parents)
    env = dict(os.environ, GIT_AUTHOR_NAME="SmoothCast integration",
               GIT_AUTHOR_EMAIL="integration@users.noreply.github.com",
               GIT_COMMITTER_NAME="SmoothCast integration",
               GIT_COMMITTER_EMAIL="integration@users.noreply.github.com",
               GIT_AUTHOR_DATE=f"@{stamp} +0000",
               GIT_COMMITTER_DATE=f"@{stamp} +0000")
    args = ["commit-tree", tree]
    for parent in parents:
        args.extend(("-p", parent))
    return identity(git(*args, "-m", message, env=env))


def prepare(base, head, branch):
    """Return a validated candidate; preserve source commits, not stale metadata."""
    identity(base)
    identity(head)
    if not BRANCH.fullmatch(branch):
        raise Refused("not a managed ticket branch")
    source = head
    if git("show", "-s", "--format=%s", head) == SUBJECT:
        parents = git("show", "-s", "--format=%P", head).split()
        if len(parents) != 1:
            raise Refused("allocation is not single-parent")
        source = parents[0]
        if (git("diff", "--name-only", source, head) != VERSION_PATH
                or git("show", f"{head}:{VERSION_PATH}") !=
                shipment_source(git("show", f"{source}:{VERSION_PATH}"), source).strip()):
            raise Refused("not an exact generated allocation")
    if ancestor(source, base):
        raise Refused("source is already integrated; no duplicate PATCH")
    common = git("merge-base", base, source)
    for path in (VERSION_PATH, "CHANGELOG.md"):
        if git("log", "--full-history", "--no-merges", "--format=%H",
               f"{base}..{source}", "--", path):
            raise Refused(f"source history changes generated metadata: {path}")
        if git("diff", "--name-only", common, source, "--", path):
            raise Refused(f"source tree changes generated metadata: {path}")
    if ancestor(base, source):
        rebased = source
    else:
        # Object-only merge preserves source ancestry and never checks out
        # candidate files. Git refuses real conflicts, including add/add.
        tree = identity(git("merge-tree", "--write-tree", "--no-messages", base, source))
        rebased = commit_tree(tree, [base, source], "chore(integration): merge current develop into source")
    old = git("show", f"{base}:{VERSION_PATH}")
    if git("show", f"{rebased}:{VERSION_PATH}") != old:
        raise Refused("source merge changed version metadata")
    if not git("diff", "--name-only", base, rebased):
        raise Refused("source has no remaining change")
    # Reuse the exact current candidate without changing its check identity.
    if source == rebased and head != source:
        validate(base, head, branch)
        return head
    with tempfile.TemporaryDirectory(prefix="sc-integration-index-") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git("read-tree", rebased, env=env)
        # Preserve the canonical trailing newline, which Git show's wrapper strips.
        original = subprocess.check_output(["git", "show", f"{rebased}:{VERSION_PATH}"], text=True)
        blob = git("hash-object", "-w", "--stdin", data=shipment_source(original, rebased))
        mode = git("ls-tree", rebased, "--", VERSION_PATH).split()[0]
        if mode != "100644":
            raise Refused("canonical version file is not a regular file")
        git("update-index", "--cacheinfo", f"{mode},{blob},{VERSION_PATH}", env=env)
        tree = identity(git("write-tree", env=env))
    candidate = commit_tree(tree, [rebased], SUBJECT)
    validate(base, candidate, branch)
    return candidate


def gh(*args):
    return run("gh", *args, "--repo", REPO)


def inspect(number):
    row = json.loads(gh("pr", "view", str(number), "--json", FIELDS))
    if (row.get("number") != number or row.get("state") != "OPEN"
            or row.get("baseRefName") != "develop" or row.get("isCrossRepository") is not False
            or row.get("isDraft") is not False or row.get("autoMergeRequest") is not None
            or LABEL not in {label.get("name") for label in row.get("labels", [])}
            or not BRANCH.fullmatch(row.get("headRefName") or "")):
        raise Refused("PR is not explicitly handed off, or still has independent auto-merge enabled")
    identity(row.get("headRefOid"))
    return row


def refresh():
    git("fetch", "--no-tags", "origin", "+refs/heads/develop:refs/remotes/origin/develop")
    return identity(git("rev-parse", "origin/develop"))


def integrate(number, apply):
    row = inspect(number)
    branch, head = row["headRefName"], row["headRefOid"]
    base = refresh()
    git("fetch", "--no-tags", "origin", f"refs/heads/{branch}")
    if git("rev-parse", "FETCH_HEAD") != head:
        raise Refused("ticket head changed during fetch")
    candidate = prepare(base, head, branch)
    if not apply:
        print(f"PR #{number}: candidate {candidate[:12]} (dry run)", flush=True)
        return True
    if inspect(number)["headRefOid"] != head or refresh() != base:
        raise Refused("PR/base changed before publication; retry next sweep")
    if candidate != head:
        git("push", f"--force-with-lease=refs/heads/{branch}:{head}",
            "origin", f"{candidate}:refs/heads/{branch}")
    if inspect(number)["headRefOid"] != candidate or refresh() != base:
        raise Refused("PR/base changed before merge; retry next sweep")
    # No --auto or --admin: only this lane requests the immediate merge.
    # Pending mandatory checks retain this exact head for the next sweep.
    try:
        gh("pr", "merge", str(number), "--merge", "--match-head-commit", candidate)
    except Refused:
        if ancestor(candidate, refresh()):
            print(f"PR #{number}: merged (acknowledgement recovered)", flush=True)
            return True
        print(f"PR #{number}: waiting for merge eligibility; retained {candidate[:12]}", flush=True)
        return False
    if not ancestor(candidate, refresh()):
        raise Refused("merge outcome not yet confirmed")
    print(f"PR #{number}: integrated {candidate[:12]}", flush=True)
    return True


@contextmanager
def exclusive():
    # One designated coordinator host. GitHub's strict fresh-base check is
    # still required against other hosts, manual merges or legacy clients.
    common = Path(git("rev-parse", "--git-common-dir")).resolve()
    with (common / "sc-integration.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # OS releases lock on exit, including process crash.


def sweep(apply, limit):
    rows = json.loads(gh("pr", "list", "--base", "develop", "--state", "open",
                         "--label", LABEL, "--limit", "100", "--json", "number"))
    for row in sorted(rows, key=lambda item: item["number"])[:limit]:
        number = row["number"]
        try:
            if not integrate(number, apply):
                break  # keep the allocated head stable while required checks run
        except (Refused, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"PR #{number}: preserved; {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="publish and merge opted-in PRs")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--limit", type=int, default=20, choices=range(1, 101))
    args = parser.parse_args()
    os.environ["GH_PROMPT_DISABLED"] = "1"
    # Never operate on a fork or an arbitrary remote.
    origin = git("remote", "get-url", "origin").removesuffix(".git")
    if origin not in (f"https://github.com/{REPO}", f"git@github.com:{REPO}"):
        raise Refused("origin must be the canonical SmoothCast repository")
    with exclusive():
        while True:
            try:
                sweep(args.apply, args.limit)
            except (Refused, subprocess.SubprocessError) as exc:
                print(f"queue unavailable: {exc}", flush=True)
                if not args.watch:
                    return 1
            if not args.watch:
                return 0
            time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
