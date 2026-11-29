"""Allocate one PATCH for the latest integrated source batch, never per ticket branch."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

from check_version_history import parse_version, check_range, valid_transition
from ship_patch import patch_source


def needs_patch(tip: str, git) -> bool:
    """A version-changing first-parent transition already covers its source batch."""
    parent = git("rev-parse", tip + "^")
    before = parse_version(git("show", parent + ":src/version.py"))
    after = parse_version(git("show", tip + ":src/version.py"))
    if not valid_transition(before, after):
        raise RuntimeError(f"invalid integrated version transition: {before} -> {after}")
    return before == after


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def prepare() -> int:
    tip = git("rev-parse", "HEAD")
    if tip != git("rev-parse", "origin/develop"):
        raise RuntimeError("release candidate is not based on current develop")
    if git("status", "--porcelain"):
        raise RuntimeError("release checkout is dirty; refusing to allocate PATCH")
    if not needs_patch(tip, git):
        print("PATCH allocation already covered by version-changing tip")
        return 0
    path = Path("src/version.py")
    old = path.read_text(encoding="utf-8")
    before = parse_version(old)
    new = patch_source(old)
    after = parse_version(new)
    if after != (before[0], before[1], before[2] + 1):
        raise RuntimeError("not an exact one-step PATCH")
    path.write_text(new, encoding="utf-8")
    git("add", "--", str(path))
    git("commit", "--only", "-m", "chore(version): release " + ".".join(map(str, after)),
        "-m", "Automatic PATCH for integrated source " + tip, "--", str(path))
    check_range(tip, git("rev-parse", "HEAD"))
    print("Prepared PATCH " + ".".join(map(str, after)))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    return prepare()


if __name__ == "__main__":
    raise SystemExit(main())
