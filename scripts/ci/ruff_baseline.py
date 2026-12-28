#!/usr/bin/env python3
"""Exact-file Ruff ratchet baselines (#5831).

A rule family that cannot be enabled outright (too many existing hits) is held
by a per-file count baseline: a file may never gain hits, and a new file may
not start with any. The baseline is generated, never hand-edited:

    python3 scripts/ci/ruff_baseline.py --write B023

``--check FILE...`` judges only the named files, for every baselined rule. It runs
Ruff alone, so ship can hold a new hit even when no pytest permit is free (#8387).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "docs" / "ruff-baseline.json"
TARGETS = ("src", "scripts", "tests", "setup")
# A stale ``noqa`` can only be judged against the rules the project actually
# enforces or baselines, so RUF100 runs with the project config plus the
# baselined families rather than isolated (isolated would flag every tag).
CONTEXT = {"RUF100": ("BLE001", "B023")}


def counts(rule: str, root: Path = ROOT, targets: tuple[str, ...] = TARGETS) -> dict[str, int]:
    """Per-file hit counts for one rule, ignoring the project's own select."""
    if rule in CONTEXT:
        scope = ["--extend-select", ",".join((rule, *CONTEXT[rule]))]
    else:
        scope = ["--isolated", "--select", rule]
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *scope,
         "--output-format", "json", "--no-cache", "--", *targets],
        cwd=root, capture_output=True, text=True, check=False)
    if result.returncode not in (0, 1):
        raise RuntimeError(result.stderr.strip() or "ruff failed")
    found: dict[str, int] = {}
    for item in json.loads(result.stdout or "[]"):
        if item.get("code") != rule:
            continue
        name = Path(item["filename"]).resolve().relative_to(root.resolve()).as_posix()
        found[name] = found.get(name, 0) + 1
    return dict(sorted(found.items()))


def load() -> dict[str, dict[str, int]]:
    return json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}


def regressions(rule: str, current: dict[str, int], baseline: dict[str, int]) -> dict[str, tuple[int, int]]:
    """Files whose hit count exceeds the baseline: ``{file: (now, allowed)}``."""
    return {name: (count, baseline.get(name, 0)) for name, count in current.items()
            if count > baseline.get(name, 0)}


def check(files: list[str], root: Path = ROOT) -> list[str]:
    """New hits in *files*, one line each; files outside the ratcheted trees are not judged."""
    targets = tuple(f for f in files if f.endswith(".py") and f.split("/", 1)[0] in TARGETS
                    and (root / f).is_file())
    if not targets:
        return []
    return [f"{name}: {rule} {now} hits, {allowed} allowed"
            for rule, allowance in sorted(load().items())
            for name, (now, allowed) in regressions(rule, counts(rule, root, targets), allowance).items()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", metavar="RULE", help="regenerate the baseline for RULE")
    parser.add_argument("--check", metavar="FILE", nargs="+", help="fail when a named file gains a hit")
    args = parser.parse_args(argv)
    if args.check:
        found = check(args.check)
        for line in found:
            print(line)
        if found:
            print("Fix the code rather than raising the baseline; RUF100 is an unused noqa: delete the comment.")
        return 1 if found else 0
    if not args.write:
        parser.error("use --write RULE or --check FILE...")
    data = load()
    data[args.write] = counts(args.write)
    BASELINE.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{args.write}: {sum(data[args.write].values())} hits in {len(data[args.write])} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
