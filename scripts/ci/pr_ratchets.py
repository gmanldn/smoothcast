#!/usr/bin/env python3
"""Hold a PR that adds a debt ratchet hit (#2108).

Runs the ratchets in ``tests/static_ratchets.txt`` on the PR merge commit and,
only when something is red, again at its first parent (develop). A red that
fails the same way there, or strictly less, is develop's and does not hold the
PR; anything new or unproven does. So a red develop never stops the queue.

A hand-run takes the host test permit itself (at most ``PERMIT_WAIT``), so ``RUN_TIMEOUT``
starts once it is held (#9010). Under ship the parent already holds it.

Known limit: a ratchet already red on develop is compared on the first 40 lines
of its failure (``regression_attribution``), so a hit beyond them can slip by.
"""
from __future__ import annotations

import argparse
import contextlib
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_budget
import regression_attribution as attribution

LIST = "tests/static_ratchets.txt"
RUN_TIMEOUT = 420
PERMIT_WAIT = 180.0  # owner, #9010: the longest the ratchets queue for a test permit
UNVERIFIED = 3
_FILE_ERROR = re.compile(r"^ERROR (tests/[^\s:]+\.py)(?:\s|$)", re.M)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=120)


def listed(text: str) -> list[str]:
    return [s for line in text.splitlines() if (s := line.strip()) and not s.startswith("#")]


def run_tests(tree: Path, files: list[str], *, extra: tuple[str, ...] = (),
              limit: float = RUN_TIMEOUT) -> tuple[int, str, dict[str, tuple[str, ...]]]:
    """(exit code, output, red id -> signature) of *files* run inside *tree*."""
    env = {**os.environ, "PYTHONHASHSEED": "0", "COLUMNS": "200"}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider",
         "--continue-on-collection-errors", *extra, *files],
        cwd=tree, capture_output=True, text=True, errors="replace", env=env, timeout=limit)
    output = done.stdout + done.stderr
    red = attribution.red_signatures(output, (str(tree.resolve()), str(tree)))
    red.update({name: () for name in _FILE_ERROR.findall(output)})
    return done.returncode, output, red


@contextlib.contextmanager
def permit():
    """One host test permit for the head and base runs; nothing when a parent holds it or in CI."""
    held = process_budget.PERMIT_HELD_ENV
    env = os.environ
    if env.get("CI") or env.get("GITHUB_ACTIONS") or env.get(held, "").strip() not in ("", "0"):
        yield
        return
    print(f"waiting at most {PERMIT_WAIT:.0f}s for a test permit", flush=True)
    with process_budget.acquire(None, PERMIT_WAIT):
        before = env.get(held)
        env[held] = "1"  # the pytest permit plugin must not queue inside the run limit
        try:
            yield
        finally:
            if before is None:
                env.pop(held, None)
            else:
                env[held] = before


def new_hits(head: dict, base: dict) -> list[str]:
    """Head reds that develop does not already have in at least this bad a form."""
    return sorted(
        test for test, signature in head.items()
        if test not in base or not (
            attribution.same_failure(signature, base[test])
            or sorted(signature) == sorted(base[test])
            or attribution.improved_failure(signature, base[test])))


def check(root: Path, base: str, *, runner=run_tests) -> int:
    """0 when the head adds no ratchet hit over *base*, 3 when not run to a verdict, else 1."""
    at_head = listed((root / LIST).read_text(encoding="utf-8"))
    before = _git(root, "show", f"{base}:{LIST}")
    if before.returncode:
        print(f"cannot read {LIST} at {base}; holding")
        return 1
    # A PR cannot drop a ratchet from the list to dodge it: develop's list still runs.
    files = [f for f in dict.fromkeys([*listed(before.stdout), *at_head]) if (root / f).is_file()]
    if not files:
        print("no ratchet files to run; holding")
        return 1
    try:
        with permit():
            return _verdict(root, base, files, runner)
    except process_budget.BudgetWaitExceeded as exc:
        print(f"UNVERIFIED: no test permit within {PERMIT_WAIT:.0f}s, ratchets not run; holding ({exc})")
    except subprocess.TimeoutExpired as exc:
        print(f"UNVERIFIED: ratchet step exceeded its {exc.timeout:.0f}s run limit; holding")
    return UNVERIFIED


def _verdict(root: Path, base: str, files: list[str], runner, hit: str = "ratchet hit") -> int:
    code, output, head_red = runner(root, files)
    if code == 0:
        print(f"{hit.split()[0]}s green ({len(files)} files)")
        return 0
    print(output[-20000:])
    if not head_red:
        print(f"ratchet run exit {code} named no failing test; holding")
        return 1
    with tempfile.TemporaryDirectory(prefix="sc-ratchet-base-") as tmp:
        tree = Path(tmp) / "tree"
        try:
            if _git(root, "worktree", "add", "--detach", "-q", str(tree), base).returncode:
                print(f"cannot check out {base}; holding")
                return 1
            old = [f for f in files if (tree / f).is_file()]
            base_red = runner(tree, old)[2] if old else {}
        finally:
            _git(root, "worktree", "remove", "--force", str(tree))
    fresh = new_hits(head_red, base_red)
    for test in sorted(set(head_red) - set(fresh)):
        print(f"already red on develop, not holding: {test}")
    for test in fresh:
        print(f"NEW {hit}, holding the PR: {test}")
    if fresh:
        print("Fix: python3 -m pytest -q " + " ".join(sorted({t.split('::')[0] for t in fresh})))
    return int(bool(fresh))


def _stop(signum, _frame) -> None:
    """Unwind through every ``finally``, so a stopped run removes its base worktree (#10547)."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # the clean-up and its git must run to the end
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="HEAD^1")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, _stop)
    return check(Path.cwd(), args.base)


if __name__ == "__main__":
    raise SystemExit(main())
