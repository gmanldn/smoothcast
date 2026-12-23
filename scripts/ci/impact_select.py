#!/usr/bin/env python3
"""Map changed files to the tests that can observe them (#2314).

    python3 scripts/ci/impact_select.py [--base REF | FILE ...] [--json]

A static import graph (AST, transitive) over src/, scripts/, setup/ and tests/
gives, per test file, every repo file it can reach. A change selects every test
whose reach includes it. Parsing is cached by git blob SHA, so only edited files
are re-parsed. Over-approximation costs speed only; anything the graph cannot
reason about (conftest, pytest config, unparsable source) fails closed to the
full suite, so a skip is always justified by the map.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = ("src", "scripts", "setup", "tests", "fakecast")
SKIP_DIRS = {"__pycache__", ".git", "node_modules", ".venv", "venv", "build", "dist"}
CACHE_VERSION = 3  # AST records now include declarative pytest plugin dependencies
FULL_TRIGGERS = ("conftest.py", "pyproject.toml", "pytest.ini", ".pytest.ini", "setup.cfg", "tox.ini")
# Collection and regression-attribution policy consumed outside the Python graph.
SHARED_TEST_DATA = ("tests/quarantine.json",)
_STR_OK = re.compile(r"^\S{1,200}$")


def blob_sha(path: Path) -> str:
    """Git blob object id of a file (no subprocess)."""
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


_STAMP_LINE = re.compile(r'^[+-](PATCH = \d+|BUILD_ALLOCATION = "[0-9a-f]{40}")$')
_STAMP_META = re.compile(r"^(index |--- a/src/version\.py$|\+\+\+ b/src/version\.py$|@@ )")
VERSION_TESTS = ("tests/test_version_integrity.py",)
VERSION_SCRIPTS = ("scripts/ci/check_version_history.py",)


# A pyproject.toml edit proven (tomllib, per key) to touch only these is not a suite-wide
# change: it selects the tests that read pyproject.toml or test packaging (see select()).
# Its basename stays ``pyproject.toml``, so a reader without this rule (an older checkout
# consuming a newer deferral) sees a full-suite trigger and fails CLOSED, never empty.
PYPROJECT_CONFIG = "config-only/pyproject.toml"
CONFIG_ONLY_TABLES = (("tool", "mypy"), ("tool", "ruff"), ("tool", "coverage", "report"))
_PACKAGING_TEST = re.compile(r"packag|manifest|install|wheel|sdist")


def _pop(table: dict, path: tuple[str, ...]):
    for key in path[:-1]:
        table = table.get(key)
        if not isinstance(table, dict):
            return None
    return table.pop(path[-1], None)


def pyproject_narrowing(old: str, new: str) -> list[str] | None:
    """Paths that replace ``pyproject.toml`` in a selection, or None to stay fail-closed.

    Allowed: edits confined to CONFIG_ONLY_TABLES, and additions to
    ``[tool.setuptools] py-modules`` (each added module contributes ``src/<name>.py`` to the
    normal import-graph selection). Every other key must compare equal after parsing. A
    removal, any other setuptools key, an unparsable file or no tomllib (Python 3.10)
    returns None.
    """
    try:
        import tomllib
        before, after = tomllib.loads(old), tomllib.loads(new)
    except (ImportError, ValueError):
        return None
    for path in CONFIG_ONLY_TABLES:
        _pop(before, path), _pop(after, path)
    old_mods = _pop(before, ("tool", "setuptools", "py-modules"))
    new_mods = _pop(after, ("tool", "setuptools", "py-modules"))
    if before != after:
        return None
    if old_mods != new_mods:
        if not (isinstance(old_mods, list) and isinstance(new_mods, list)
                and all(isinstance(m, str) for m in old_mods + new_mods)):
            return None
        if not set(old_mods) <= set(new_mods) or len(set(new_mods)) != len(new_mods):
            return None
    added = sorted(set(new_mods or []) - set(old_mods or []))
    return [PYPROJECT_CONFIG, *(f"src/{name}.py" for name in added)]


def narrow_pyproject(changed: list[str], old: str | None, new: str | None) -> list[str]:
    """*changed* with ``pyproject.toml`` replaced when the edit is provably config-only."""
    if "pyproject.toml" not in changed or old is None or new is None:
        return changed
    extra = pyproject_narrowing(old, new)
    if extra is None:
        return changed
    rest = [c for c in changed if c != "pyproject.toml"]
    return rest + [e for e in extra if e not in rest]


def version_stamp_only(diff: str) -> bool:
    """True only for the generated PATCH/BUILD_ALLOCATION stamp in src/version.py and nothing else.

    *diff* is ``git show -U0 --format= <sha>`` output. Any other file, header kind (new, deleted,
    renamed, mode) or body line returns False, so unsure means the normal full selection.
    """
    lines = diff.splitlines()
    if not lines or lines[0] != "diff --git a/src/version.py b/src/version.py":
        return False
    body = 0
    for line in lines[1:]:
        if _STAMP_LINE.match(line):
            body += 1
        elif not _STAMP_META.match(line):
            return False
    return body > 0


def _is_test(rel: str) -> bool:
    return rel.startswith("tests/") and Path(rel).name.startswith("test_") and rel.endswith(".py")


_DYNAMIC_IMPORTS = {"import_module", "__import__", "reload"}


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def _pytest_plugin_names(node: ast.AST) -> set[str] | None:
    """Names from a declarative pytest_plugins assignment; None means uncertain."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    else:
        return set()
    if not any(isinstance(target, ast.Name) and target.id == "pytest_plugins" for target in targets):
        return set()
    if isinstance(node, ast.AugAssign):
        return None
    value = node.value
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        specs = value.value.split(",") if value.value else []
    elif isinstance(value, (ast.List, ast.Tuple)):
        if not all(isinstance(item, ast.Constant) and isinstance(item.value, str)
                   for item in value.elts):
            return None
        specs = [item.value for item in value.elts]
    else:
        return None
    names = set()
    for spec in specs:
        parts = spec.strip().split(".")
        if not all(part.isidentifier() for part in parts):
            return None
        names.update((parts[0], parts[-1]))
    return names


def _parse(path: Path) -> dict | None:
    """Imports, path-like strings and unresolved dynamic imports for one file."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError):
        return None
    names: set[str] = set()
    strings: set[str] = set()
    unknown_dynamic_import = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            plugins = _pytest_plugin_names(node)
            if plugins is None:
                unknown_dynamic_import = True
            else:
                names.update(plugins)
        elif isinstance(node, ast.Import):
            for a in node.names:
                names.update((a.name.split(".")[0], a.name.split(".")[-1]))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.update((node.module.split(".")[0], node.module.split(".")[-1]))
            names.update(a.name for a in node.names if a.name != "*")
        elif isinstance(node, ast.Call) and _call_name(node) in _DYNAMIC_IMPORTS:
            arg = node.args[0] if node.args else next(
                (kw.value for kw in node.keywords if kw.arg in ("name", "module")), None)
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                names.update((arg.value.split(".")[0], arg.value.split(".")[-1]))
            else:
                # A computed module name can load any project module. Preserve
                # selection safety by conservatively linking this file to the
                # possible import universe below.
                unknown_dynamic_import = True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and _STR_OK.match(node.value):
            strings.add(node.value)
    return {"names": sorted(names), "strings": sorted(strings),
            "unknown_dynamic_import": unknown_dynamic_import}


def _walk(root: Path):
    if (root / "conftest.py").is_file():
        yield "conftest.py"
    for top in SCAN_DIRS:
        for dirpath, dirnames, filenames in os.walk(root / top):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                if fn.endswith(".py"):
                    yield (Path(dirpath) / fn).relative_to(root).as_posix()


def default_cache_path(root: Path = ROOT) -> Path | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=root, capture_output=True,
                             text=True, timeout=20, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return (root / out).resolve() / "sc-impact-index.json"


class Index:
    def __init__(self, root: Path, records: dict[str, dict], parsed: int):
        self.root, self.records, self.parsed = root, records, parsed
        self.broken = sorted(r for r, v in records.items() if v.get("names") is None)
        self.tests = sorted(r for r in records if _is_test(r))
        stems: dict[str, set[str]] = {}
        names: dict[str, set[str]] = {}
        for rel in records:
            stems.setdefault(Path(rel).stem, set()).add(rel)
            names.setdefault(Path(rel).name, set()).add(rel)
        self._deps: dict[str, set[str]] = {}
        for rel, rec in records.items():
            deps: set[str] = set()
            for n in rec.get("names") or ():
                deps |= stems.get(n, set())
            for s in rec.get("strings") or ():
                if s in records:
                    deps.add(s)
                if s.endswith(".py"):  # "src/x.py" or Path(...) / "x.py"
                    deps |= names.get(s.rsplit("/", 1)[-1], set())
            if rec.get("unknown_dynamic_import"):
                # A dynamic import in production code can resolve to any
                # indexed production module. Keep this edge local to tests
                # that reach the importing module; do not make every test a
                # dependent of every production module. A dynamic import in
                # a test may load another test module, so that case includes
                # the full indexed set.
                deps.update(candidate for candidate in records
                            if Path(rel).name == "conftest.py" or rel.startswith("tests/")
                            or not _is_test(candidate))
            deps -= {r for r in deps if Path(r).name == "conftest.py"}  # implicit: FULL_TRIGGERS
            deps.discard(rel)
            self._deps[rel] = deps
        # Build the reverse adjacency once per snapshot, not once per
        # commit in a potentially very large qualification batch.
        self._rdeps: dict[str, set[str]] = {}
        for rel, deps in self._deps.items():
            for dep in deps:
                self._rdeps.setdefault(dep, set()).add(rel)
        self._reach: dict[str, set[str]] = {}
        # Pytest loads conftest implicitly. Its helper imports are shared inputs
        # too, even when a test file never mentions them directly.
        self.shared = {rel for rel in records if Path(rel).name == "conftest.py"}
        for rel in tuple(self.shared):
            self.shared.update(self.dependencies(rel))

    def dependencies(self, rel: str) -> set[str]:
        """Every repo file reachable from *rel* through imports (transitive, excludes itself)."""
        if rel not in self._reach:
            seen: set[str] = set()
            stack = [rel]
            while stack:
                for d in self._deps.get(stack.pop(), ()):
                    if d not in seen:
                        seen.add(d)
                        stack.append(d)
            seen.discard(rel)
            self._reach[rel] = seen
        return self._reach[rel]

    def blob_of(self, rel: str) -> str:
        return self.records[rel]["sha"]

    def mentions(self, test: str, basename: str) -> bool:
        return any(basename in s for s in self.records[test].get("strings") or ())


def build_index(root: Path = ROOT, cache_path: Path | None = None) -> Index:
    cached: dict[str, dict] = {}
    if cache_path is not None:
        try:
            blob = json.loads(cache_path.read_text())
            if blob.get("version") == CACHE_VERSION:
                cached = blob["blobs"]
        except (OSError, ValueError, KeyError, AttributeError):
            cached = {}
    records: dict[str, dict] = {}
    blobs: dict[str, dict] = {}
    parsed = 0
    for rel in _walk(root):
        sha = blob_sha(root / rel)
        hit = cached.get(sha)
        if hit is None:
            hit = _parse(root / rel) or {"names": None, "strings": []}
            parsed += 1
        blobs[sha] = hit
        records[rel] = {**hit, "sha": sha}
    if cache_path is not None and (parsed or len(blobs) != len(cached)):
        try:
            tmp = cache_path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"version": CACHE_VERSION, "blobs": blobs}))
            os.replace(tmp, cache_path)
        except OSError:
            pass
    return Index(root, records, parsed)


class Selection(NamedTuple):
    tests: list[str]      # run now (impacted within max_depth, nearest first)
    full: bool
    reason: str
    deferred: list[str] = []  # impacted but farther than max_depth: owed to the batch certifier


def select(changed: list[str], root: Path = ROOT, cache_path: Path | None = None,
           max_depth: int | None = None, stamp_only: bool = False, idx: Index | None = None) -> Selection:
    """Impacted tests for *changed*. ``max_depth`` bounds import distance (1 = direct importers);
    tests beyond it are returned as ``deferred`` so the batch certifier still owes them."""
    idx = idx or build_index(root, cache_path)
    # Exact marker only; any other spelling of a trigger (e.g. the retired
    # "pyproject.toml#config") or an unknown "#" marker fails closed.
    trigger = [c for c in changed if c != PYPROJECT_CONFIG
               and (c in SHARED_TEST_DATA or Path(c).name in FULL_TRIGGERS or "#" in c
                    or any(Path(c).name.startswith(t) for t in FULL_TRIGGERS))]
    if trigger:
        return Selection(idx.tests, True, f"fail-closed: {trigger[0]} affects every test")
    if idx.broken:
        print(f"WARNING: impact_select cannot parse {', '.join(idx.broken[:5])}; selecting the FULL suite "
              "(unresolved conflict markers or a syntax error?)", file=sys.stderr)
        return Selection(idx.tests, True, f"fail-closed: cannot parse {idx.broken[0]}")
    if idx.shared.intersection(changed):
        return Selection(idx.tests, True, "fail-closed: shared fixture dependency changed")
    stamp = stamp_only and changed == ["src/version.py"]
    if stamp:  # generated stamp: only the version-history gate and integrity test can observe it
        changed = [f for f in VERSION_SCRIPTS if f in idx.records]
    # Deleted or unindexed Python files can have importers that disappeared
    # from the current graph. Do not silently certify their old dependants.
    unknown = [rel for rel in changed if rel.endswith(".py") and rel not in idx.records]
    if unknown:
        return Selection(idx.tests, True, f"fail-closed: unindexed Python path {unknown[0]}")
    dist: dict[str, int] = {}
    frontier = [c for c in changed if c in idx.records]
    if PYPROJECT_CONFIG in changed:  # code that reads pyproject.toml at runtime changes behaviour too
        tests, seeded = set(idx.tests), set(frontier)
        frontier += sorted(r for r in idx.records if r not in tests and r not in seeded
                           and idx.mentions(r, "pyproject.toml"))
    for c in frontier:
        dist[c] = 0
    depth = 0
    while frontier:
        depth += 1
        nxt = []
        for f in frontier:
            for r in idx._rdeps.get(f, ()):
                if r not in dist:
                    dist[r] = depth
                    nxt.append(r)
        frontier = nxt
    for rel in changed:
        if rel == PYPROJECT_CONFIG:  # proven config-only: tests that read it or test packaging
            for t in idx.tests:
                if idx.mentions(t, "pyproject.toml") or _PACKAGING_TEST.search(Path(t).name):
                    dist[t] = min(dist.get(t, 1), 1)
        elif not rel.endswith(".py"):
            for t in idx.tests:
                if idx.mentions(t, Path(rel).name):
                    dist[t] = min(dist.get(t, 1), 1)
    for t in VERSION_TESTS if stamp else ():
        if t in idx.records:
            dist[t] = 1
    hit = sorted((dist[t], t) for t in idx.tests if t in dist)
    near = [t for d, t in hit if max_depth is None or d <= max_depth]
    far = [t for d, t in hit if max_depth is not None and d > max_depth]
    why = ("version stamp only; " if stamp else "") + f"{len(near)} run + {len(far)} deferred of {len(idx.tests)} tests reach {len(changed)} changed file(s)"
    return Selection(near, False, why, far)


def changed_since(base: str, root: Path = ROOT) -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=root, capture_output=True,
                         text=True, timeout=60, check=True).stdout
    return [line for line in out.splitlines() if line]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*")
    parser.add_argument("--base", help="diff base ref instead of explicit files")
    parser.add_argument("--max-depth", type=int, help="import distance bound; farther tests are deferred")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    changed = changed_since(args.base) if args.base else args.files
    sel = select(changed, ROOT, default_cache_path(), args.max_depth)
    if args.json:
        print(json.dumps(sel._asdict()))
    else:
        print("\n".join(sel.tests))
        print(f"# {'FULL' if sel.full else 'impacted'}: {sel.reason}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
