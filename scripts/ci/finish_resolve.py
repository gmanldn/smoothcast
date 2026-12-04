"""Resolve whether a ticket head is integrated when ``finish`` runs (#2342).

An auto-merge may squash or rebase, so the local HEAD need not be an ancestor
of ``origin/develop``. Then the merged PR for the branch is the proof: its
head commit must equal our HEAD and its merge commit must be on develop.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path


def _git_ok(root: Path, *args: str) -> bool:
    return subprocess.run(["git", *args], cwd=root, capture_output=True).returncode == 0


def merged_pr_commit(root: Path, branch: str, head: str, remote: str,
                     timeout: int = 30) -> str:
    """Merge commit on *remote* of the merged PR whose head is *head*, else ''."""
    try:
        out = subprocess.run(
            ["gh", "pr", "list", "--head", branch, "--state", "merged", "-L", "5",
             "--json", "headRefOid,mergeCommit,baseRefName"],
            cwd=root, capture_output=True, text=True, timeout=timeout)
        rows = json.loads(out.stdout or "[]") if out.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    for row in rows if isinstance(rows, list) else []:
        merge = ((row or {}).get("mergeCommit") or {}).get("oid") or ""
        if (row.get("headRefOid") == head and row.get("baseRefName") == "develop" and merge
                and (_git_ok(root, "cat-file", "-e", merge + "^{commit}") or
                     _git_ok(root, "fetch", "-q", "origin", "develop"))
                and _git_ok(root, "merge-base", "--is-ancestor", merge, remote)):
            return merge
    return ""


def integrated_head(root: Path, branch: str, head: str, remote: str) -> str:
    """The commit on develop that carries *head*: HEAD itself, the PR merge commit, or ''."""
    if _git_ok(root, "merge-base", "--is-ancestor", head, remote):
        return head
    return merged_pr_commit(root, branch, head, remote)
