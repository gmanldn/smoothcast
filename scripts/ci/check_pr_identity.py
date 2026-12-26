#!/usr/bin/env python3
"""Read-only pre-merge identity guard for the current develop base."""
from __future__ import annotations

import argparse
import ast
import hashlib
import os
from collections import Counter
from pathlib import PurePosixPath
import re
import subprocess
import sys
import time

from check_version_history import (
    VERSION_FILE, VersionHistoryError, check_range, git, parse_version, valid_transition,
    recovery_version, validate_recovery,
)
from ship_patch import MARKER, PatchAllocationError, shipment_source

SHA = re.compile(r"[0-9a-f]{40}")
# Owner approval to retire tests, modelled on visual_approval: exact SHA-256 digests of the
# removed-scope list, whitespace-separated, set by the owner where the coordinator runs and as
# the repository variable of the same name. A comment, a label or PR text grants nothing.
RETIREMENT_ENV = "SC_TEST_RETIREMENT_DIGESTS"


def retirement_digest(names: str) -> str:
    """The token the owner approves: it names exactly this set of removed test scopes."""
    return hashlib.sha256(names.encode("utf-8")).hexdigest()


def retirement_approved(names: str, approved: str) -> bool:
    allowed = approved.split()   # exact digests only; no wildcard
    if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in allowed):
        raise VersionHistoryError("invalid test retirement approval configuration")
    return retirement_digest(names) in allowed


def _test_nodes(tree, prefix=""):
    """Count named test scopes without importing or collecting candidate code."""
    nodes = Counter()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            nodes.update(_test_nodes(node, prefix + node.name + "::"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            nodes[prefix + node.name] += 1
    return nodes


class TestRemoval(VersionHistoryError):
    """Deterministic rejection, unlike timeouts or incomplete object reads."""


class InvalidTestSource(VersionHistoryError):
    """An immutable test blob cannot be parsed."""


def _test_blob_batch(read, objects):
    """Read exact immutable test blobs within the existing aggregate byte budget."""
    sizes = []
    total = 0
    for offset in range(0, len(objects), 128):
        batch = objects[offset:offset + 128]
        data = ("\n".join(batch) + "\n").encode("ascii")
        rows = read("cat-file", "--batch-check", data=data).splitlines()
        if len(rows) != len(batch):
            raise VersionHistoryError("incomplete test blob metadata")
        for oid, row in zip(batch, rows):
            fields = row.split()
            if (len(fields) != 3 or fields[0] != oid.encode("ascii")
                    or fields[1] != b"blob" or not fields[2].isdigit()):
                raise VersionHistoryError("invalid test blob metadata")
            size = int(fields[2])
            total += size
            if size > 2 * 1024 * 1024 or total > 8 * 1024 * 1024:
                raise VersionHistoryError("test retention audit exceeded size budget")
            sizes.append(size)

    blobs = []
    for offset in range(0, len(objects), 128):
        batch = objects[offset:offset + 128]
        data = ("\n".join(batch) + "\n").encode("ascii")
        raw = read("cat-file", "--batch", data=data)
        cursor = 0
        for oid, size in zip(batch, sizes[offset:offset + len(batch)]):
            header = f"{oid} blob {size}\n".encode("ascii")
            if raw[cursor:cursor + len(header)] != header:
                raise VersionHistoryError("invalid test blob header")
            cursor += len(header)
            stop = cursor + size
            if raw[stop:stop + 1] != b"\n":
                raise VersionHistoryError("incomplete test blob payload")
            blobs.append(raw[cursor:stop])
            cursor = stop + 1
        if cursor != len(raw):
            raise VersionHistoryError("unexpected test blob payload")
    return blobs


def playwright_driven(source):
    """Recognise explicit Playwright imports and literal pytest.importorskip calls."""
    nodes = list(ast.walk(source if isinstance(source, ast.AST) else ast.parse(source)))
    pytest_names, require_names = set(), set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split('.')[0] == 'playwright':
                    return True
                if alias.name == 'pytest':
                    pytest_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if (node.module or '').split('.')[0] == 'playwright':
                return True
            if node.module == 'pytest':
                require_names.update(alias.asname or alias.name for alias in node.names
                                     if alias.name == 'importorskip')
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Name) and func.id in require_names
                or isinstance(func, ast.Attribute) and func.attr == 'importorskip'
                and isinstance(func.value, ast.Name) and func.value.id in pytest_names):
            continue
        arg = node.args[0] if node.args else next(
            (kw.value for kw in node.keywords if kw.arg == 'modname'), None)
        if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                and arg.value.split('.')[0] == 'playwright'):
            return True
    return False


def _require_browser_registration(read, head, browser_paths):
    """Read the literal candidate registry only when an explicit suite needs it."""
    explicit = {p for p in browser_paths if not p.startswith("tests/test_major_browser_journeys")}
    if not explicit:
        return
    raw = read("show", f"{head}:scripts/ci/major_browser_smoke.py")
    try:
        if len(raw) > 256 * 1024:
            raise ValueError("registry too large")
        tree = ast.parse(raw)
        definitions = [node.value for node in tree.body if isinstance(node, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == "EXISTING_BROWSER_SUITES"
                               for t in node.targets)]
        if len(definitions) != 1:
            raise ValueError("missing or ambiguous registry")
        entries = ast.literal_eval(definitions[0])
        if type(entries) not in (tuple, list) or not all(isinstance(p, str) for p in entries):
            raise ValueError("invalid registry entries")
    except (SyntaxError, ValueError, TypeError, RecursionError) as exc:
        raise VersionHistoryError("unreadable browser qualification registry") from exc
    missing = explicit - set(entries)
    if missing:
        raise VersionHistoryError("unregistered browser qualification suites: " + ", ".join(sorted(missing)))


def preserve_tests(base: str, head: str) -> None:
    """Bounded immutable-object retention and browser enrollment check."""
    deadline = time.monotonic() + 5

    def read(*args, data=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VersionHistoryError("test retention audit exceeded time budget")
        try:
            return subprocess.run(["git", *args], input=data, capture_output=True,
                                  check=True, timeout=remaining).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise VersionHistoryError("test retention audit incomplete") from exc

    fields = read("diff", "--raw", "--no-abbrev", "-z", "--no-renames", "--diff-filter=ADMT",
                  base, head, "--", "tests/").split(b"\0")
    if fields.pop() != b"" or len(fields) % 2:
        raise VersionHistoryError("invalid test retention diff")
    changed = []
    objects = []
    for metadata, raw in zip(fields[::2], fields[1::2]):
        path = raw.decode("utf-8")
        name = PurePosixPath(path).name
        if not name.endswith(".py") or not (name.startswith("test_") or name.endswith("_test.py")):
            continue
        parts = metadata.split()
        if len(parts) != 5 or not parts[0].startswith(b":"):
            raise VersionHistoryError("invalid test retention diff metadata")
        status = parts[4]
        if status == b"T":
            raise TestRemoval(f"test module removed or changed type: {path}")
        if status not in (b"A", b"D", b"M"):
            raise VersionHistoryError("invalid test retention change type")
        pair = [field.decode("ascii") for field in parts[2:4]]
        if any(not re.fullmatch(r"[0-9a-f]{40}", oid) for oid in pair):
            raise VersionHistoryError("invalid test blob identity")
        before_oid, after_oid = pair
        if status == b"A":
            before_oid = None
        elif status == b"D":
            after_oid = None
        changed.append((path, before_oid, after_oid))
        objects.extend(oid for oid in (before_oid, after_oid) if oid is not None)

    blobs = iter(_test_blob_batch(read, objects))
    before_all = Counter()
    after_all = Counter()
    browser_paths = set()
    for path, before_oid, after_oid in changed:
        if time.monotonic() >= deadline:
            raise VersionHistoryError("test retention audit exceeded time budget")
        try:
            if before_oid is not None:
                before_all.update(set(_test_nodes(ast.parse(next(blobs), filename=path))))
            if after_oid is not None:
                tree = ast.parse(next(blobs), filename=path)
                after_all.update(set(_test_nodes(tree)))
                if (path.startswith("tests/test_") and path.count("/") == 1
                        and playwright_driven(tree)):
                    browser_paths.add(path)
        except (SyntaxError, ValueError) as exc:
            raise InvalidTestSource(f"invalid test source: {path}") from exc
    # A name counts once per file: a later same-named def shadows the earlier one, so
    # deleting the dead copy removes no running test. Across files it still counts.
    lost = before_all - after_all
    if lost:
        names = ", ".join(f"{name} (x{count})" if count > 1 else name
                           for name, count in sorted(lost.items()))
        if not retirement_approved(names, os.environ.get(RETIREMENT_ENV, "")):
            # The digest leads so a truncated notice still carries it.
            raise TestRemoval("test scopes removed from changed test files (owner approval digest "
                              f"{retirement_digest(names)}): {names}")
    _require_browser_registration(read, head, browser_paths)


def validate(base: str, head: str, branch: str, *, release_authorization=None) -> None:
    if not SHA.fullmatch(base) or not SHA.fullmatch(head) or base == head:
        raise VersionHistoryError("distinct full base/head SHAs required")
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, head],
                      capture_output=True).returncode:
        raise VersionHistoryError("PR must rebase on the current develop tip")
    preserve_tests(base, head)
    old = git("show", f"{base}:{VERSION_FILE}")
    new = git("show", f"{head}:{VERSION_FILE}")
    assert old is not None and new is not None
    before, after = parse_version(old), parse_version(new)
    recovery = recovery_version(base)
    if recovery is not None:
        parent = git("rev-parse", head + "^")
        if (branch.startswith(("sc/release-", "release/v")) or parent == base
                or git("rev-parse", parent + "^1") != base
                or git("show", f"{parent}:{VERSION_FILE}") != old
                or validate_recovery(head, parent) != recovery or after != recovery):
            raise VersionHistoryError("regressed develop requires exact high-water recovery")
        check_range(base, head)
        if int(git("show", "-s", "--format=%ct", head)) < int(git("show", "-s", "--format=%ct", base)):
            raise VersionHistoryError("recovery head committer date is older than current develop")
        return
    if branch.startswith("release/v"):
        # The normal transition policy is unchanged. Only the owner-attested
        # canonical MINOR reconciliation can take this separate exact path.
        from release_admission import verify_admission
        verify_admission(".", base, head, branch, release_authorization, parse_version=parse_version)
        return
    if not valid_transition(before, after):
        raise VersionHistoryError(f"invalid release transition {before} -> {after}")
    if branch.startswith("sc/release-"):
        paths = git("diff", "--name-only", base, head)
        if paths != VERSION_FILE or after <= before:
            raise VersionHistoryError("release PR must only advance canonical version")
        if after == (before[0], before[1], before[2] + 1) and new != shipment_source(old, base):
            raise VersionHistoryError("PATCH PR must contain the exact numeric change")
        if branch.startswith("sc/release-patch-"):
            if after != (before[0], before[1], before[2] + 1):
                raise VersionHistoryError("automatic release must advance exactly one PATCH")
            if git("rev-parse", head + "^") != base:
                raise VersionHistoryError("automatic release must be directly based on develop")
    else:
        parent = git("rev-parse", head + "^")
        if (after != (before[0], before[1], before[2] + 1)
                or parent == base
                or git("show", f"{parent}:{VERSION_FILE}") != old
                or git("diff", "--name-only", parent, head) != VERSION_FILE
                or git("show", "-s", "--format=%s", head) != f"chore(version): advance shipment PATCH {MARKER}"
                or new != shipment_source(old, parent)):
            raise VersionHistoryError("ticket PR must end with exactly one fresh source-bound PATCH")
        if len((git("rev-list", "--parents", "-n", "1", head) or "").split()) != 2:
            raise VersionHistoryError("PATCH allocation must be single-parent")
    # Validate intermediate history, not only the resulting file.
    check_range(base, head)
    if int(git("show", "-s", "--format=%ct", head)) < int(git("show", "-s", "--format=%ct", base)):
        raise VersionHistoryError("head committer date is older than current develop")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--branch", required=True)
    args = parser.parse_args(argv)
    try:
        validate(args.base, args.head, args.branch, release_authorization=os.environ.get("SC_RELEASE_ADMISSION"))
    except (VersionHistoryError, PatchAllocationError, ValueError, RuntimeError) as exc:
        print(f"PR IDENTITY REFUSED: {exc}", file=sys.stderr)
        return 1
    print("Current develop ancestry and monotonic release identity verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
