#!/usr/bin/env python3
"""Focused contributor checks using the existing host permit and private logs.

Not a ship or qualification receipt. No shell, arbitrary flags or new runner.
"""
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import re
import sys

import agent

MAX_FILES = 3
MIN_COMPACT_BYTES = 512
_TEST = re.compile(r"tests/(?:[A-Za-z0-9_-]+/)*test_[A-Za-z0-9_-]+\.py\Z")
_PROGRESS = re.compile(r"\.+\s*(?:\[\s*\d{1,3}%\])?\Z")
_PASSED = re.compile(r"=*[ ]*[1-9]\d* passed in \d+(?:\.\d+)?s[ ]*=*\Z")


def targets(paths: list[str], root: Path) -> list[str]:
    """Only literal existing Python test files inside this checkout."""
    if not 1 <= len(paths) <= MAX_FILES or len(set(paths)) != len(paths):
        raise ValueError("choose one to three distinct test files")
    for path in paths:
        if not _TEST.fullmatch(path) or str(PurePosixPath(path)) != path:
            raise ValueError("use literal tests/test_*.py paths")
        file = root / path
        if not file.is_file() or not file.resolve().is_relative_to(root.resolve()):
            raise ValueError("test file missing or outside checkout")
    return paths


def plain_success(output: str) -> bool:
    """Compress only ordinary all-pass pytest progress, never warnings or skips."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return bool(lines and _PASSED.fullmatch(lines[-1])
                and all(_PROGRESS.fullmatch(line) for line in lines[:-1]))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+")
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args(argv)
    try:
        paths = targets(args.files, agent.ROOT)
        if not 5 <= args.timeout <= 600:
            raise ValueError("timeout must be 5..600 seconds")
    except ValueError as exc:
        parser.error(str(exc))
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *paths]
    result, reason = agent.run_headless_check(command, timeout=args.timeout)
    if result is None:
        print("UNVERIFIED: " + agent.redact(reason), file=sys.stderr)
        return 2
    stdout, stderr = result.stdout or "", result.stderr or ""
    combined = stdout + stderr
    # Keep the complete output outside tracked source before omitting anything.
    log = agent.private_log_path("focused-check", combined)
    if (result.returncode == 0 and not stderr and log is not None
            and len(combined.encode("utf-8")) > MIN_COMPACT_BYTES
            and plain_success(combined)):
        print(agent.summarize_output(stdout, stderr, 0, label="focused pytest", log_path=log))
    else:
        print(agent.redact(combined), end="" if combined.endswith("\n") else "\n")
        if log is not None:
            print(f"Full private log: {log}")
        else:
            print("Private log unavailable; no output compacted", file=sys.stderr)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
