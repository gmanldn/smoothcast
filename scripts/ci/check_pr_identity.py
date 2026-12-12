#!/usr/bin/env python3
"""Read-only pre-merge identity guard for the current develop base."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from pathlib import PurePosixPath
import re
import subprocess
import sys
import time

from check_version_history import (
    VERSION_FILE, VersionHistoryError, check_range, git, parse_version, valid_transition,
    recovery_version, validate_recovery,
)
from ship_patch import MARKER, PatchAllocationError, shipment_source

SHA = re.compile(r"[0-9a-f]{40}")


def _test_nodes(tree, prefix=""):
    """Count named test scopes without importing or collecting candidate code."""
    nodes = Counter()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            nodes.update(_test_nodes(node, prefix + node.name + "::"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            nodes[prefix + node.name] += 1
    return nodes


class TestRemoval(VersionHistoryError):
    """Deterministic rejection, unlike timeouts or incomplete object reads."""


def preserve_tests(base: str, head: str) -> None:
    """Bounded immutable-object retention check; no checkout or test execution."""
    deadline = time.monotonic() + 5

    def read(*args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VersionHistoryError("test retention audit exceeded time budget")
        try:
            return subprocess.run(["git", *args], capture_output=True, check=True,
                                  timeout=remaining).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise VersionHistoryError("test retention audit incomplete") from exc

    fields = read("diff", "--name-status", "-z", "--no-renames", "--diff-filter=DMT",
                  base, head, "--", "tests/").split(b"\0")
    if fields.pop() != b"" or len(fields) % 2:
        raise VersionHistoryError("invalid test retention diff")
    total = 0
    for status, raw in zip(fields[::2], fields[1::2]):
        path = raw.decode("utf-8")
        name = PurePosixPath(path).name
        if not name.endswith(".py") or not (name.startswith("test_") or name.endswith("_test.py")):
            continue
        if status != b"M":
            raise TestRemoval(f"test module removed or changed type: {path}")
        trees = []
        for sha in (base, head):
            obj = f"{sha}:{path}"
            size = int(read("cat-file", "-s", obj))
            total += size
            if size > 2 * 1024 * 1024 or total > 8 * 1024 * 1024:
                raise VersionHistoryError("test retention audit exceeded size budget")
            try:
                trees.append(_test_nodes(ast.parse(read("show", obj), filename=path)))
            except (SyntaxError, ValueError) as exc:
                raise VersionHistoryError(f"invalid test source: {path}") from exc
        lost = trees[0] - trees[1]
        if lost:
            raise TestRemoval(f"test scopes removed: {path}: {', '.join(sorted(lost))}")


def validate(base: str, head: str, branch: str) -> None:
    if not SHA.fullmatch(base) or not SHA.fullmatch(head) or base == head:
        raise VersionHistoryError("distinct full base/head SHAs required")
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, head],
                      capture_output=True).returncode:
        raise VersionHistoryError("PR must rebase on the current develop tip")
    preserve_tests(base, head)
    old = git("show", f"{base}:{VERSION_FILE}")
    new = git("show", f"{head}:{VERSION_FILE}")
    assert old is not None and new is not None
    before, after = parse_version(old), parse_version(new)
    recovery = recovery_version(base)
    if recovery is not None:
        parent = git("rev-parse", head + "^")
        if (branch.startswith("sc/release-") or parent == base
                or git("rev-parse", parent + "^1") != base
                or git("show", f"{parent}:{VERSION_FILE}") != old
                or validate_recovery(head, parent) != recovery or after != recovery):
            raise VersionHistoryError("regressed develop requires exact high-water recovery")
        check_range(base, head)
        if int(git("show", "-s", "--format=%ct", head)) < int(git("show", "-s", "--format=%ct", base)):
            raise VersionHistoryError("recovery head committer date is older than current develop")
        return
    if not valid_transition(before, after):
        raise VersionHistoryError(f"invalid release transition {before} -> {after}")
    if branch.startswith("sc/release-"):
        paths = git("diff", "--name-only", base, head)
        if paths != VERSION_FILE or after <= before:
            raise VersionHistoryError("release PR must only advance canonical version")
        if after == (before[0], before[1], before[2] + 1) and new != shipment_source(old, base):
            raise VersionHistoryError("PATCH PR must contain the exact numeric change")
        if branch.startswith("sc/release-patch-"):
            if after != (before[0], before[1], before[2] + 1):
                raise VersionHistoryError("automatic release must advance exactly one PATCH")
            if git("rev-parse", head + "^") != base:
                raise VersionHistoryError("automatic release must be directly based on develop")
    else:
        parent = git("rev-parse", head + "^")
        if (after != (before[0], before[1], before[2] + 1)
                or parent == base
                or git("show", f"{parent}:{VERSION_FILE}") != old
                or git("diff", "--name-only", parent, head) != VERSION_FILE
                or git("show", "-s", "--format=%s", head) != f"chore(version): advance shipment PATCH {MARKER}"
                or new != shipment_source(old, parent)):
            raise VersionHistoryError("ticket PR must end with exactly one fresh source-bound PATCH")
        if len((git("rev-list", "--parents", "-n", "1", head) or "").split()) != 2:
            raise VersionHistoryError("PATCH allocation must be single-parent")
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
    except (VersionHistoryError, PatchAllocationError, ValueError, RuntimeError) as exc:
        print(f"PR IDENTITY REFUSED: {exc}", file=sys.stderr)
        return 1
    print("Current develop ancestry and monotonic release identity verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
