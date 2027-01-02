"""Decide whether a staged patch needs a GUI restart, from the real diff (#1971).

A pure, GTK-free, network-free, filesystem-free classifier. Given the file
manifest of the build that is running and the manifest of a candidate build it
returns a restart-scope verdict: ``none`` when the running process's loaded code
is provably byte-identical (an identity-only version bump excepted), otherwise
``core``. Unknown, unreadable, malformed or oversized input fails safe to
``core``.

The classifier performs no I/O of its own: the caller supplies byte readers and
only ``src/version.py`` is ever read. Path safety, size and digest validation and
the bytecode-cache rule are reused from ``managed_generations`` and
``managed_activation``; do not re-implement them here. This module ships the
verdict only -- staging, the UI and activation wire it in elsewhere.
"""
from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from typing import Callable, Mapping

import managed_activation as ma
import managed_generations as mg

SCOPE_NONE = "none"
SCOPE_CORE = "core"

# Bounded work: at most this many changed paths that the app may load. The others need no restart.
MAX_CHANGED_PATHS = 2000
# version_identity_only never parses a source larger than this (fail safe).
MAX_VERSION_BYTES = 262144
# Truncation of the diagnostics carried in a Verdict.
MAX_CORE_PATHS = 20
MAX_CHANGED_PATHS_REPORTED = 50

_VERSION_PATH = "src/version.py"
_IDENTITY_NAMES = frozenset({"MAJOR", "MINOR", "PATCH", "BUILD_ALLOCATION"})
_IDENTITY_CONSTANT = "__smoothcast_identity__"
# Conservative allowlist: a changed path is non-loaded ONLY when it matches one
# of these. Everything else is loaded. Do not widen here without evidence.
_NON_LOADED_PREFIXES = ("docs/", "tests/", ".github/", ".kilo/", "scripts/ci/", "packaging/")
# Owner ruling 28 Dec 2026 (#1973 item 4). test_restart_scope.py fails if the app starts using these.
_NON_LOADED_FILES = frozenset({"LICENSE", ".dockerignore", "data/parity.yml", "data/mesh_basics.yml"})

ReadBytes = Callable[[str], "bytes | None"]


@dataclass(frozen=True)
class Change:
    path: str
    kind: str  # "added" | "removed" | "modified"


@dataclass(frozen=True)
class Verdict:
    scope: str  # SCOPE_NONE or SCOPE_CORE only
    reason: str  # short fixed token
    total_changed: int
    core_paths: tuple[str, ...]  # at most 20 paths that forced core, sorted
    changed_paths: tuple[str, ...]  # at most 50, sorted, for diagnostics only


def _signature(entry: object) -> tuple[object, object] | None:
    """Read the (size, sha256) pair from a validated manifest entry."""
    if not isinstance(entry, dict):
        return None
    return (entry.get("size"), entry.get("sha256"))


def diff_manifests(old: Mapping, new: Mapping) -> list[Change]:
    """Return the added/removed/modified paths, sorted by path.

    A pure structural diff: callers pass already-validated manifests. Entries
    whose ``size``/``sha256`` pair is unchanged are not reported.
    """
    old_map = old if isinstance(old, Mapping) else {}
    new_map = new if isinstance(new, Mapping) else {}
    changed: list[Change] = []
    for name in sorted(set(old_map) | set(new_map), key=lambda value: (str(value),)):
        before, after = old_map.get(name), new_map.get(name)
        if before is None:
            changed.append(Change(str(name), "added"))
        elif after is None:
            changed.append(Change(str(name), "removed"))
        elif _signature(before) != _signature(after):
            changed.append(Change(str(name), "modified"))
    return changed


def _scrub_identity(tree: ast.Module) -> ast.Module | None:
    """Mask only canonical literal identity assignments, never executable expressions."""
    seen: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id not in _IDENTITY_NAMES:
            continue
        if target.id in seen or not isinstance(node.value, ast.Constant):
            return None
        seen.add(target.id)
        value = node.value.value
        if target.id == "BUILD_ALLOCATION":
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
                return None
        elif type(value) is not int or value < 0:
            return None
        node.value = ast.Constant(value=_IDENTITY_CONSTANT)
    if not {"MAJOR", "MINOR", "PATCH"} <= seen:
        return None
    return tree


def version_identity_only(old_source: bytes, new_source: bytes) -> bool:
    """True when two ``src/version.py`` sources differ only in identity values.

    Only the top-level ``MAJOR``/``MINOR``/``PATCH``/``BUILD_ALLOCATION``
    assignments may change. Any other edit -- a new function, import, changed
    string, changed ``__version__`` expression or syntax error -- returns False.
    Sources are parsed with ``ast`` and never executed. Oversized, non-UTF-8 or
    missing sources return False (fail safe).
    """
    if not isinstance(old_source, bytes) or not isinstance(new_source, bytes):
        return False
    trees = []
    for raw in (old_source, new_source):
        if len(raw) > MAX_VERSION_BYTES:
            return False
        try:
            raw.decode("utf-8")
        except UnicodeError:
            return False
        try:
            tree = ast.parse(raw)
        except (SyntaxError, ValueError, TypeError, RecursionError):
            return False
        scrubbed = _scrub_identity(tree)
        if scrubbed is None:
            return False
        trees.append(scrubbed)
    try:
        return ast.dump(trees[0]) == ast.dump(trees[1])
    except RecursionError:
        return False


def _validated(entries: object) -> dict[str, tuple[int, str]] | None:
    """Validated name -> (size, sha256) map, or None when invalid/empty."""
    try:
        planned = mg._manifest(entries)
    except mg.StageError:
        return None
    except (TypeError, ValueError, AttributeError):
        return None
    if not planned:
        return None
    return {name: (size, digest) for name, size, digest in planned}


def _version_matches(raw: object, entry: tuple[int, str]) -> bool:
    """Bound version bytes to the exact validated manifest entry."""
    return (isinstance(raw, bytes) and len(raw) == entry[0]
            and len(raw) <= MAX_VERSION_BYTES
            and hashlib.sha256(raw).hexdigest() == entry[1])


def _non_loaded(path: str) -> bool:
    """True only for the conservative non-loaded allowlist (case-sensitive)."""
    if path in _NON_LOADED_FILES or ("/" not in path and path.endswith(".md")):
        return True
    return path.startswith(_NON_LOADED_PREFIXES)


def _verdict(scope: str, reason: str, total: int, core: list[str],
             changed: list[str]) -> Verdict:
    return Verdict(
        scope=scope,
        reason=reason,
        total_changed=total,
        core_paths=tuple(sorted(core)[:MAX_CORE_PATHS]),
        changed_paths=tuple(sorted(changed)[:MAX_CHANGED_PATHS_REPORTED]),
    )


def classify(old: Mapping, new: Mapping, *, read_old: ReadBytes,
             read_new: ReadBytes) -> Verdict:
    """Classify a running manifest against a candidate manifest; never raises.

    ``read_old``/``read_new`` are called at most once, only for
    ``src/version.py``, and only when that path is modified. Every other path
    uses the manifest digest alone.
    """
    old_map, new_map = _validated(old), _validated(new)
    if old_map is None or new_map is None:
        return _verdict(SCOPE_CORE, "invalid_manifest", 0, [], [])

    changes = [c for c in diff_manifests(old, new) if not ma._is_bytecode_cache(c.path)]
    total = len(changes)
    if total == 0:
        return _verdict(SCOPE_NONE, "identical", 0, [], [])
    # A new installation has none of the tests and docs, and the update has them all (#10851).
    if sum(not _non_loaded(c.path) for c in changes) > MAX_CHANGED_PATHS:
        return _verdict(SCOPE_CORE, "oversized", total, [], [c.path for c in changes])

    core: list[str] = []
    for change in changes:
        if change.path == _VERSION_PATH:
            if change.kind != "modified":
                core.append(change.path)
                continue
            try:
                old_source = read_old(_VERSION_PATH)
                new_source = read_new(_VERSION_PATH)
            except (OSError, ValueError, TypeError, RecursionError):
                old_source = new_source = None
            if old_source is None or new_source is None:
                # Missing evidence is not proof of a necessary restart.
                return _verdict(SCOPE_CORE, "unreadable_version", total,
                                [change.path], [c.path for c in changes])
            if (not _version_matches(old_source, old_map[change.path])
                    or not _version_matches(new_source, new_map[change.path])):
                return _verdict(SCOPE_CORE, "version_bytes_mismatch", total,
                                [change.path], [c.path for c in changes])
            if not version_identity_only(old_source, new_source):
                core.append(change.path)
        elif not _non_loaded(change.path):
            core.append(change.path)

    changed = [c.path for c in changes]
    if core:
        return _verdict(SCOPE_CORE, "loaded_path_changed", total, core, changed)
    return _verdict(SCOPE_NONE, "non_loaded_only", total, [], changed)
