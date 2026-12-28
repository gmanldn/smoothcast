"""Bounded immutable changed-file check for configuration-independent held Ruff rules."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import time

RULES = ("B023", "BLE001")
ROOTS = ("src", "scripts", "tests", "setup")
BASELINE = "docs/ruff-baseline.json"
SHA = re.compile(r"[0-9a-f]{40}")
MAX_FILES = 128
MAX_BYTES = 8 * 1024 * 1024


class DeltaError(ValueError):
    """Incomplete observation, never a clean lint result."""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DeltaError("duplicate JSON key")
        result[key] = value
    return result


def _path(name):
    if not isinstance(name, str) or "\\" in name:
        return False
    path = PurePosixPath(name)
    return (str(path) == name and len(path.parts) > 1 and path.parts[0] in ROOTS
            and ".." not in path.parts and path.suffix == ".py")


def _baseline(raw):
    data = json.loads(raw, object_pairs_hook=_unique)
    if type(data) is not dict or any(rule not in data for rule in RULES):
        raise DeltaError("missing held-rule baseline")
    for rule in RULES:
        counts = data[rule]
        if type(counts) is not dict or any(not _path(name) or type(count) is not int or count < 0
                                         for name, count in counts.items()):
            raise DeltaError("invalid held-rule allowance")
    return data


def _inventory(raw):
    entries = {}
    for row in raw.split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        path = name.decode("utf-8")
        if _path(path):
            if path in entries or not SHA.fullmatch(oid):
                raise DeltaError("invalid immutable file inventory")
            entries[path] = (mode, kind, oid)
    return entries


def _findings(result, expected, allowances):
    rows = json.loads(result.stdout, object_pairs_hook=_unique)
    if (type(rows) is not list or result.returncode not in (0, 1)
            or bool(rows) != bool(result.returncode)):
        raise DeltaError("incomplete Ruff result")
    counts = Counter()
    for item in rows:
        if (type(item) is not dict or item.get("code") not in RULES
                or not isinstance(item.get("filename"), str)):
            raise DeltaError("unexpected Ruff diagnostic")
        path = expected.get(Path(item["filename"]).resolve())
        if path is None:
            raise DeltaError("Ruff diagnosed an unexpected file")
        counts[path, item["code"]] += 1
    return [f"{path}: {rule} {count} > {allowances[rule].get(path, 0)}"
            for (path, rule), count in sorted(counts.items())
            if count > allowances[rule].get(path, 0)]


def check_delta(repo, base, head, *, budget=20, lint=subprocess.run):
    """Compare trusted baseline and exact candidate blobs; never import candidate code."""
    if not all(isinstance(rev, str) and SHA.fullmatch(rev) for rev in (base, head)):
        raise DeltaError("full commit identities required")
    deadline = time.monotonic() + budget

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise DeltaError("held-rule delta exceeded time budget")
        return left

    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", str(repo), *args],
                                       timeout=remaining())

    before = _baseline(git("show", f"{base}:{BASELINE}"))
    after = _baseline(git("show", f"{head}:{BASELINE}"))
    increases = [f"{name}: {rule} allowance increased"
                 for rule in RULES for name, count in sorted(after[rule].items())
                 if count > before[rule].get(name, 0)]
    if increases:
        return increases
    names = git("diff", "--no-renames", "--diff-filter=AMT", "--name-only", "-z",
                base, head, "--", *ROOTS).decode("utf-8").split("\0")
    if any(name.endswith(".py") and not _path(name) for name in names):
        raise DeltaError("unrepresentable Python source path")
    selected = {name for name in names if _path(name)}
    reduced = {name for rule in RULES for name, count in before[rule].items()
               if after[rule].get(name, 0) < count}
    if not selected and not reduced:
        return []
    entries = _inventory(git("ls-tree", "-r", "-z", head, "--", *ROOTS))
    selected |= reduced & entries.keys()
    if len(selected) > MAX_FILES or not selected <= entries.keys():
        raise DeltaError("held-rule delta inventory exceeds budget or is incomplete")
    if not selected:
        return []
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        expected = {}
        total = 0
        for path in sorted(selected):
            mode, kind, oid = entries[path]
            if mode not in ("100644", "100755") or kind != "blob":
                raise DeltaError("nonregular Python source")
            size = int(git("cat-file", "-s", oid))
            total += size
            if size < 0 or total > MAX_BYTES:
                raise DeltaError("held-rule delta exceeds byte budget")
            raw = git("cat-file", "blob", oid)
            if len(raw) != size:
                raise DeltaError("incomplete source blob")
            target = root / path
            if target.resolve() != target or target.exists():
                raise DeltaError("ambiguous temporary source path")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            expected[target] = path
        result = lint([sys.executable, "-I", "-m", "ruff", "check", "--isolated",
                       "--select", ",".join(RULES), "--output-format", "json", "--no-cache",
                       "--", *map(str, expected)], cwd=root, capture_output=True, text=True,
                      timeout=remaining(), check=False)
        if result.returncode not in (0, 1) or len(result.stdout) > MAX_BYTES:
            raise DeltaError("Ruff execution failed or exceeded output budget")
        return _findings(result, expected, after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    try:
        findings = check_delta(Path.cwd(), args.base, args.head)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"held-rule delta unavailable: {exc}\n")
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
