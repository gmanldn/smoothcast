"""Check changed top-level Python tests and guard-policy changes against the weak-test baseline.

Use the exact Git objects, not the checkout's mutable files. The full repository
ratchet remains independent. Run before installing test dependencies.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess

import weak_test_guard as guard

TEST_PATH = re.compile(r"tests/[^/]+\.py\Z")
GUARD_PATH = "scripts/ci/weak_test_guard.py"
SHA = re.compile(r"[0-9a-f]{40}\Z")
BASELINE_PATH = "docs/weak-test-baseline.json"


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *args])


def _baseline(repo: Path, revision: str) -> dict[str, dict[str, int]]:
    data = json.loads(_git(repo, "show", f"{revision}:{BASELINE_PATH}"))
    if not isinstance(data, dict) or any(
        not isinstance(rules, dict) or any(type(count) is not int or count < 0 for count in rules.values())
        for rules in data.values()
    ):
        raise ValueError("invalid weak-test baseline counts")
    return data


def check_delta(repo: Path, base: str, head: str) -> list[guard.Finding]:
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("weak-test delta requires full commit SHAs")
    names = _git(repo, "diff", "--name-only", "-z", "--no-renames",
                 "--diff-filter=AM", base, head, "--", "tests/", GUARD_PATH)
    paths = [name.decode("utf-8") for name in names.split(b"\0") if name]
    selected = sorted(path for path in paths if TEST_PATH.fullmatch(path))
    baseline = _baseline(repo, base)
    candidate = _baseline(repo, head)
    increases = [guard.Finding(BASELINE_PATH, 1, "baseline-increase",
                              f"{path}: {rule} allowance increased from {old} to {count}")
                 for path, rules in sorted(candidate.items()) for rule, count in sorted(rules.items())
                 if count > (old := baseline.get(path, {}).get(rule, 0))]
    # Reducing debt is only safe when the remaining source earns the reduction.
    # Check those files even when the diff changed only the baseline.
    reduced = {path for path, rules in baseline.items() if TEST_PATH.fullmatch(path)
               and any(candidate.get(path, {}).get(rule, 0) < count
                       for rule, count in rules.items())}
    policy_changed = GUARD_PATH in paths
    if reduced or policy_changed:
        names = _git(repo, "ls-tree", "-r", "--name-only", "-z", head, "--", "tests/")
        surviving = {name.decode("utf-8") for name in names.split(b"\0") if name}
        # A changed checker can affect unchanged sources. Match the full ratchet's
        # top-level Python inventory; ordinary commits still scan only their delta.
        affected = ({path for path in surviving if TEST_PATH.fullmatch(path)}
                    if policy_changed else reduced & surviving)
        selected = sorted(set(selected) | affected)
    strict = {path: {rule: min(count, candidate.get(path, {}).get(rule, 0))
                     for rule, count in baseline.get(path, {}).items()}
              for path in selected}
    findings = [finding for path in selected
                for finding in guard.check_source(_git(repo, "show", f"{head}:{path}").decode("utf-8"), path)]
    return increases + guard.over_baseline(findings, strict)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        findings = check_delta(args.repo, args.base, args.head)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"weak-test delta unavailable: {exc}\n")
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
