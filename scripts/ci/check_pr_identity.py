#!/usr/bin/env python3
"""Read-only pre-merge identity guard for the current develop base."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

from check_version_history import (
    VERSION_FILE, VersionHistoryError, check_range, git, parse_version, valid_transition,
)
from ship_patch import patch_source

SHA = re.compile(r"[0-9a-f]{40}")


def validate(base: str, head: str, branch: str) -> None:
    if not SHA.fullmatch(base) or not SHA.fullmatch(head) or base == head:
        raise VersionHistoryError("distinct full base/head SHAs required")
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, head],
                      capture_output=True).returncode:
        raise VersionHistoryError("PR must rebase on the current develop tip")
    old = git("show", f"{base}:{VERSION_FILE}")
    new = git("show", f"{head}:{VERSION_FILE}")
    assert old is not None and new is not None
    before, after = parse_version(old), parse_version(new)
    if not valid_transition(before, after):
        raise VersionHistoryError(f"invalid release transition {before} -> {after}")
    if branch.startswith("sc/release-"):
        paths = git("diff", "--name-only", base, head)
        if paths != VERSION_FILE or after <= before:
            raise VersionHistoryError("release PR must only advance canonical version")
        if after == (before[0], before[1], before[2] + 1) and new != patch_source(old):
            raise VersionHistoryError("PATCH PR must contain the exact numeric change")
        if branch.startswith("sc/release-patch-"):
            if after != (before[0], before[1], before[2] + 1):
                raise VersionHistoryError("automatic release must advance exactly one PATCH")
            if git("rev-parse", head + "^") != base:
                raise VersionHistoryError("automatic release must be directly based on develop")
    elif old != new:
        raise VersionHistoryError("ticket PR must not edit canonical release source")
    # Validate intermediate history, not only the resulting file.
    check_range(base, head)
    if int(git("show", "-s", "--format=%ct", head)) < int(git("show", "-s", "--format=%ct", base)):
        raise VersionHistoryError("head committer date is older than current develop")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--branch", required=True)
    args = parser.parse_args(argv)
    try:
        validate(args.base, args.head, args.branch)
    except (VersionHistoryError, ValueError, RuntimeError) as exc:
        print(f"PR IDENTITY REFUSED: {exc}", file=sys.stderr)
        return 1
    print("Current develop ancestry and monotonic release identity verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
