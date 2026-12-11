#!/usr/bin/env python3
"""Validate source-bound test-impact declarations, without executing ticket code.

Preflight only: valid declarations describe evidence; they do not qualify a build.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

SHA = re.compile(r"[0-9a-f]{40}")
KINDS = ("unit", "regression", "mutation", "smoke")
DISPOSITIONS = {"added", "updated", "existing", "not_applicable"}
STATUSES = {"passed", "failed", "skipped", "unverified"}
LIMIT = 128 * 1024


class Invalid(ValueError):
    """A declaration cannot support admission."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def parse(raw):
    require(len(raw) <= LIMIT, "declaration exceeds size limit")
    try:
        return json.loads(raw, object_pairs_hook=unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise Invalid("invalid declaration JSON") from exc


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                            check=False, timeout=15)
    require(result.returncode == 0, f"git {args[0]} failed")
    return result.stdout


def changed_paths(root, base, head):
    require(isinstance(base, str) and SHA.fullmatch(base), "full base SHA required")
    require(isinstance(head, str) and SHA.fullmatch(head), "full source SHA required")
    common = git(root, "merge-base", base, head).decode().strip()
    require(common == base, "declaration base must be the source merge-base")
    # NUL delimiters preserve spaces, tabs and newlines in filenames. No rename
    # inference: a retired file remains visible as a deletion.
    fields = git(root, "diff", "--no-ext-diff", "--no-renames", "--name-status",
                 "-z", base, head, "--").decode("utf-8").split("\0")
    require(fields[-1] == "" and len(fields) % 2 == 1, "invalid change inventory")
    changes = {fields[i + 1]: fields[i] for i in range(0, len(fields) - 1, 2)}
    require(changes, "source has no changed paths")
    return changes


def test_path(path):
    return path.startswith("tests/") and path.endswith(".py")


def test_files(root, head):
    """One object-only inventory; symlinks and submodules are not test files."""
    rows = git(root, "ls-tree", "-r", "-z", head, "--", "tests/").decode("utf-8").split("\0")
    files = set()
    for row in rows[:-1]:
        header, sep, path = row.partition("\t")
        require(sep, "invalid test tree inventory")
        if header.startswith(("100644 blob ", "100755 blob ")) and test_path(path):
            files.add(path)
    return files


def prose_only(path):
    return path.endswith(".md") and (path.startswith("docs/") or "/" not in path)


def validate(declaration, *, base, head, changes, exists):
    require(isinstance(declaration, dict), "declaration must be an object")
    require(type(declaration.get("schema")) is int and declaration["schema"] == 1,
            "unsupported declaration schema")
    require(declaration.get("base") == base and declaration.get("head") == head,
            "declaration does not match exact base/source SHA")
    require(nonempty(declaration.get("preserved")), "preserved behaviour required")
    rows = declaration.get("impact")
    require(isinstance(rows, list) and rows, "nonempty impact list required")
    covered = set()
    unverified = []
    for row in rows:
        require(isinstance(row, dict), "impact row must be an object")
        paths = row.get("paths")
        require(isinstance(paths, list) and paths and all(isinstance(p, str) for p in paths),
                "impact paths required")
        require(len(set(paths)) == len(paths) and not covered.intersection(paths),
                "duplicate impact paths")
        require(set(paths) <= changes.keys(), "unknown impact path")
        covered.update(paths)
        require(nonempty(row.get("behaviour")), "changed behaviour required")
        checks = row.get("checks")
        require(isinstance(checks, dict) and set(checks) == set(KINDS),
                "unit, regression, mutation and smoke dispositions required")
        for kind in KINDS:
            check = checks[kind]
            require(isinstance(check, dict), f"{kind}: expected object")
            disposition = check.get("disposition")
            require(isinstance(disposition, str) and disposition in DISPOSITIONS,
                    f"{kind}: invalid disposition")
            require(nonempty(check.get("rationale")), f"{kind}: rationale required")
            if disposition == "not_applicable":
                require(not check.get("tests") and not check.get("evidence"),
                        f"{kind}: N/A cannot claim evidence")
                continue
            tests = check.get("tests")
            require(isinstance(tests, list) and tests and all(nonempty(t) for t in tests),
                    f"{kind}: named tests required")
            for selector in tests:
                path, sep, node = selector.partition("::")
                require(test_path(path) and sep and nonempty(node) and exists(path),
                        f"{kind}: test selector must name an existing test file and node")
            evidence = check.get("evidence")
            require(isinstance(evidence, dict), f"{kind}: evidence required")
            status = evidence.get("status")
            require(isinstance(status, str) and status in STATUSES, f"{kind}: invalid evidence status")
            if status == "passed":
                require(evidence.get("sha") == head and nonempty(evidence.get("command"))
                        and nonempty(evidence.get("environment"))
                        and type(evidence.get("passed")) is int and evidence["passed"] > 0
                        and type(evidence.get("failed")) is int and evidence["failed"] == 0
                        and type(evidence.get("skipped")) is int and evidence["skipped"] == 0,
                        f"{kind}: passing evidence must name exact source, command, environment and positive clean counts")
            else:
                require(nonempty(evidence.get("reason")), f"{kind}: missing evidence reason")
                unverified.append(kind)
        if not all(prose_only(p) for p in paths):
            require(any(checks[k]["disposition"] != "not_applicable" for k in ("unit", "regression")),
                    "non-prose changes require unit or regression protection")
    require(covered == changes.keys(), "impact declaration omits changed paths")
    retirements = declaration.get("retired_tests", {})
    require(isinstance(retirements, dict), "retired_tests must be an object")
    deleted = {p for p, status in changes.items() if status == "D" and test_path(p)}
    require(set(retirements) == deleted, "deleted test files require explicit retirement records")
    for path, record in retirements.items():
        require(isinstance(record, dict) and nonempty(record.get("reason")),
                f"{path}: retirement rationale required")
        replacements = record.get("replacements")
        require(isinstance(replacements, list) and replacements and
                all(isinstance(p, str) and test_path(p) and p != path and exists(p)
                    for p in replacements), f"{path}: existing replacement test files required")
    return sorted(set(unverified))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        changes = changed_paths(args.root, args.base, args.head)
        declaration = parse(sys.stdin.buffer.read(LIMIT + 1))

        files = test_files(args.root, args.head)
        missing = validate(declaration, base=args.base, head=args.head, changes=changes,
                           exists=files.__contains__)
    except (Invalid, OSError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f"Test-impact declaration REFUSED: {exc}", file=sys.stderr)
        return 1
    print("Test-impact declaration VALID; self-reported evidence is not qualification.")
    if missing:
        print("UNVERIFIED or nonpassing: " + ", ".join(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
