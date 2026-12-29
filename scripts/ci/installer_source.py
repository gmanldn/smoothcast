#!/usr/bin/env python3
"""Admit the exact commit a native installer lane may build (#10361).

Reads EXPECTED_SHA and, for the develop commit that was dispatched, GITHUB_SHA. A commit is
accepted if it is on develop, or if it is a published release candidate by the same rule
Verify uses: the current head of its own ``candidates/v<version>-<sha8>`` branch, one line of
commits on top of develop. Anything else is refused before it is checked out.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from candidate_verify import SHA, git, verify_untagged  # noqa: E402


def admit(develop: str, wanted: str, *, read=git) -> str:
    """Return which rule accepted *wanted*; raise ValueError otherwise."""
    if not SHA.fullmatch(develop) or not SHA.fullmatch(wanted):
        raise ValueError("a full 40-character lowercase commit SHA is required")
    try:
        read("merge-base", "--is-ancestor", wanted, develop)
    except subprocess.CalledProcessError:  # not an ancestor, or not a commit fetched with develop
        return "candidate " + verify_untagged(develop, wanted, read=read)
    return "develop"


def main() -> int:
    wanted = os.environ.get("EXPECTED_SHA", "")
    try:
        rule = admit(os.environ.get("GITHUB_SHA", ""), wanted)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"admitted {wanted} ({rule})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
