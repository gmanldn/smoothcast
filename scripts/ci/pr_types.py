#!/usr/bin/env python3
"""Hold a PR that adds a type error (#10773).

Runs mypy as verify.yml does, on the PR merge commit, and only when that is red again at its first
parent (develop). An error develop already has does not hold the PR, so a red develop never stops the
queue. Run it with a Python that has mypy and nothing else: installed packages can change the result.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import re
import subprocess
import sys
import tempfile

_ERROR = re.compile(r"^(?P<file>[^:\n]+\.pyi?):(?:\d+:)* error: (?P<text>.+)$", re.M)


def run_mypy(tree: Path) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", "mypy", "--no-pretty", "--no-color-output"], cwd=tree,
                          capture_output=True, text=True, errors="replace", timeout=240)
    return done.returncode, done.stdout + done.stderr


def errors(output: str) -> Counter[str]:
    """Each error without its line number, which an unrelated edit above it can move."""
    return Counter(f"{hit['file']}: {hit['text']}".replace("\\", "/") for hit in _ERROR.finditer(output))


def check(root: Path, base: str, *, runner=run_mypy) -> int:
    """0 when the head adds no type error over *base*, else 1."""
    code, output = runner(root)
    print(output)
    if code == 0:
        return 0
    head = errors(output)
    if not head:
        print(f"mypy exit {code} named no error; holding")
        return 1
    with tempfile.TemporaryDirectory(prefix="sc-types-base-") as tmp:
        tree = Path(tmp) / "tree"
        subprocess.run(["git", "worktree", "add", "--detach", "-q", str(tree), base], cwd=root, check=True, timeout=120)
        try:
            before = errors(runner(tree)[1])
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=root, check=False, timeout=120)
    for error in sorted(head & before):
        print(f"already on develop, not holding: {error}")
    fresh = head - before
    for error in sorted(fresh):
        print(f"NEW type error, holding the PR: {error}")
    return int(bool(fresh))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="HEAD^1")
    raise SystemExit(check(Path.cwd(), parser.parse_args().base))
