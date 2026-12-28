#!/usr/bin/env python3
"""MINOR/MAJOR version bumps may only arrive through the runner's release PR (CI2, #7073).

Only the runner's ``promote.py`` cuts ``vX.Y.0``; its PR comes from a ``release/vX.Y.0`` branch.
Pure decision, stdlib only. Wire it into a pull_request workflow with ``--head-ref "$GITHUB_HEAD_REF"``.
"""
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys


def release_tag_for(branch: str, base: str | None) -> str:
    """Return the immutable release tag; recovery attempts bind the full base SHA."""
    match = re.fullmatch(r"release/(v[0-9]+\.[0-9]+\.0)(?:-reconcile-([0-9a-f]{40}))?", branch) if isinstance(branch, str) else None
    if match is None or (match[2] is not None and match[2] != base):
        raise ValueError("noncanonical release branch or reconciliation base")
    return match[1]


def authority_error(before: tuple[int, int, int], after: tuple[int, int, int],
                    head_ref: str | None, *, base_sha: str | None = None) -> str | None:
    """Why this version change is not allowed, or None."""
    expected = f"release/v{after[0]}.{after[1]}.0"
    if head_ref and head_ref.startswith("release/v") and "-reconcile" in head_ref:
        if (base_sha and re.fullmatch(r"[0-9a-f]{40}", base_sha)
                and after == (before[0], before[1] + 1, 1)
                and head_ref == f"{expected}-reconcile-{base_sha}"):
            return None  # Exact authenticated admission remains mandatory.
        return "MINOR recovery requires the exact next release and current base"
    if after[:2] == before[:2]:
        return None                     # PATCH-only (or unchanged): the normal ticket flow
    if head_ref == expected:
        return None
    return (f"MINOR/MAJOR bump {'.'.join(map(str, before))} -> {'.'.join(map(str, after))} from branch "
            f"{head_ref or '(unknown)'!r}: only the runner's promote.py release PR ({expected}) may do this")


def _parse(text: str) -> tuple[int, int, int]:
    major, minor, patch = (int(x) for x in text.split("."))
    return major, minor, patch


def _version_at(revision: str) -> str:
    """Read the canonical MAJOR/MINOR/PATCH constants from a Git revision."""
    try:
        source = subprocess.run(
            ["git", "show", f"{revision}:src/version.py"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"cannot read src/version.py at {revision!r}") from exc

    values: dict[str, int] = {}
    try:
        tree = ast.parse(source, filename=f"{revision}:src/version.py")
    except SyntaxError as exc:
        raise ValueError(f"cannot parse src/version.py at {revision!r}") from exc
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in {"MAJOR", "MINOR", "PATCH"}
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, int)):
            values[node.targets[0].id] = node.value.value
    if set(values) != {"MAJOR", "MINOR", "PATCH"}:
        raise ValueError(f"src/version.py at {revision!r} lacks integer MAJOR/MINOR/PATCH constants")
    return ".".join(str(values[name]) for name in ("MAJOR", "MINOR", "PATCH"))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--before", help="MAJOR.MINOR.PATCH on the base")
    p.add_argument("--after", help="MAJOR.MINOR.PATCH on the PR head")
    p.add_argument("--base-sha", help="read the base version from this Git revision")
    p.add_argument("--head-sha", help="read the PR version from this Git revision")
    p.add_argument("--head-ref", default="")
    args = p.parse_args(argv)
    if args.base_sha or args.head_sha:
        if not args.base_sha or not args.head_sha or args.before or args.after:
            p.error("provide both --base-sha and --head-sha, or both --before and --after")
        try:
            before, after = _version_at(args.base_sha), _version_at(args.head_sha)
        except ValueError as exc:
            print(f"RELEASE AUTHORITY: {exc}", file=sys.stderr)
            return 2
    else:
        if not args.before or not args.after:
            p.error("provide both --base-sha and --head-sha, or both --before and --after")
        before, after = args.before, args.after
    try:
        before_version, after_version = _parse(before), _parse(after)
    except ValueError:
        print("RELEASE AUTHORITY: version must be MAJOR.MINOR.PATCH", file=sys.stderr)
        return 2
    error = authority_error(before_version, after_version, args.head_ref, base_sha=args.base_sha)
    if error:
        print(f"RELEASE AUTHORITY: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
