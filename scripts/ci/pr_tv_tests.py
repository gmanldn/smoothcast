#!/usr/bin/env python3
"""Hold a PR that breaks a test of the code that talks to or watches the TV (#10658).

``tests/tv_tests.txt`` names that code and its tests. ``--touched`` says whether the PR changes any
of it. Without it, the tests run on the PR merge commit and, only when something is red, again at
its first parent (develop): as for the ratchets, a red develop already has does not hold the PR.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import functools
from pathlib import Path
import signal
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pr_ratchets
import process_budget

LIST = "tests/tv_tests.txt"
RUN_LIMIT = 180.0  # twice this, plus the ratchets and types before it, fits the job's 10 minutes


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=120,
                          check=True).stdout


def entries(root: Path, base: str) -> list[str]:
    """Develop's list and the PR's together: a PR cannot drop a line to dodge a test."""
    before = _git(root, "show", f"{base}:{LIST}") if _git(root, "ls-tree", "--name-only", base, LIST) else ""
    head = root / LIST
    after = head.read_text(encoding="utf-8") if head.is_file() else ""
    return list(dict.fromkeys(pr_ratchets.listed(before) + pr_ratchets.listed(after)))


def touched(root: Path, base: str) -> list[str]:
    """Changed files that belong to the TV; a rename counts under both names."""
    patterns = [*entries(root, base), LIST]
    changed = _git(root, "diff", "--name-only", "--no-renames", "-z", base, "HEAD").split("\0")
    return [path for path in changed if any(fnmatchcase(path, pattern) for pattern in patterns)]


def check(root: Path, base: str, *, runner=None) -> int:
    """0 when no listed test is newly red, 3 when not run to a verdict, else 1."""
    runner = runner or functools.partial(pr_ratchets.run_tests, extra=("-n", "logical"), limit=RUN_LIMIT)
    files = [name for name in entries(root, base) if name.startswith("tests/") and (root / name).is_file()]
    if not files:
        print("no TV tests to run; holding")
        return 1
    try:
        with pr_ratchets.permit():
            return pr_ratchets._verdict(root, base, files, runner, "TV-test failure")
    except process_budget.BudgetWaitExceeded as exc:
        print(f"UNVERIFIED: no test permit, TV tests not run; holding ({exc})")
    except subprocess.TimeoutExpired as exc:
        print(f"UNVERIFIED: TV tests exceeded their {exc.timeout:.0f}s run limit; holding")
    return pr_ratchets.UNVERIFIED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base", default="HEAD^1")
    parser.add_argument("--touched", action="store_true", help="print run=true or run=false and stop")
    args = parser.parse_args(argv)
    if args.touched:
        found = touched(Path.cwd(), args.base)
        print(f"run={'true' if found else 'false'}")
        print("\n".join(found) or "no TV code changed", file=sys.stderr)
        return 0
    signal.signal(signal.SIGTERM, pr_ratchets._stop)
    return check(Path.cwd(), args.base)


if __name__ == "__main__":
    raise SystemExit(main())
