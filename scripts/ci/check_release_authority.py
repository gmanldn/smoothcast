#!/usr/bin/env python3
"""MINOR/MAJOR version bumps may only arrive through the runner's release PR (CI2, #7073).

Only the runner's ``promote.py`` cuts ``vX.Y.0``; its PR comes from a ``release/vX.Y.0`` branch.
Pure decision, stdlib only. Wire it into a pull_request workflow with ``--head-ref "$GITHUB_HEAD_REF"``.
"""
from __future__ import annotations

import argparse
import re
import sys

RELEASE_BRANCH = re.compile(r"release/v\d+\.\d+\.0")


def authority_error(before: tuple[int, int, int], after: tuple[int, int, int], head_ref: str | None) -> str | None:
    """Why this version change is not allowed, or None."""
    if after[:2] == before[:2]:
        return None                     # PATCH-only (or unchanged): the normal ticket flow
    if RELEASE_BRANCH.fullmatch(head_ref or ""):
        return None
    return (f"MINOR/MAJOR bump {'.'.join(map(str, before))} -> {'.'.join(map(str, after))} from branch "
            f"{head_ref or '(unknown)'!r}: only the runner's promote.py release PR (release/vX.Y.0) may do this")


def _parse(text: str) -> tuple[int, int, int]:
    major, minor, patch = (int(x) for x in text.split("."))
    return major, minor, patch


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--before", required=True, help="MAJOR.MINOR.PATCH on the base")
    p.add_argument("--after", required=True, help="MAJOR.MINOR.PATCH on the PR head")
    p.add_argument("--head-ref", default="")
    args = p.parse_args(argv)
    error = authority_error(_parse(args.before), _parse(args.after), args.head_ref)
    if error:
        print(f"RELEASE AUTHORITY: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
