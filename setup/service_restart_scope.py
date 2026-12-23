"""Advisory per-service restart scope from immutable dependency inventories (#8232).

An inventory must describe the complete dependency closure (including dynamic
imports and resources) of each independently managed service. An explicit
leaf has no dependencies; an absent node is unknown. Compare both generations,
never merely the candidate graph or a truncated diagnostic path list.

This is not activation authority. Until trusted inventory capture and service
isolation are wired, the existing none/core restart gate remains authoritative.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Mapping

import restart_scope as rs

SERVICES = ("portal", "mesh", "discovery", "updater", "core", "cast-agent")
MAX_EDGES = 100_000


@dataclass(frozen=True)
class DependencyView:
    """Snapshot tied to the exact validated file manifest, not the version label."""

    manifest_digest: str
    roots: Mapping[str, tuple[str, ...]]
    edges: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class ServicePlan:
    affected: tuple[str, ...]
    reason: str

    @property
    def selective(self) -> bool:
        return self.reason == "dependency_diff"


def manifest_digest(files: Mapping[str, tuple[int, str]]) -> str:
    """Stable identity over every path, size and SHA-256 in a validated manifest."""
    return hashlib.sha256(json.dumps(sorted(files.items()), separators=(",", ":"),
                                     ensure_ascii=True).encode("ascii")).hexdigest()


def _paths(values: object, available: set[str]) -> bool:
    return (isinstance(values, tuple) and len(values) <= len(available)
            and all(isinstance(path, str) and path in available for path in values)
            and len(set(values)) == len(values))


def _closures(view: DependencyView | None, files: dict[str, tuple[int, str]]) -> dict | None:
    if (not isinstance(view, DependencyView)
            or view.manifest_digest != manifest_digest(files)
            or not isinstance(view.roots, dict) or set(view.roots) != set(SERVICES)
            or not isinstance(view.edges, dict) or len(view.edges) > len(files)):
        return None
    available = set(view.edges)
    if not available <= set(files):
        return None
    count = 0
    for children in view.edges.values():
        if not _paths(children, available):
            return None
        count += len(children)
        if count > MAX_EDGES:
            return None
    result = {}
    for service in SERVICES:
        roots = view.roots[service]
        if not roots or not _paths(roots, available):
            return None
        seen, pending = set(), list(roots)
        while pending:
            path = pending.pop()
            if path not in seen:
                seen.add(path)
                pending.extend(view.edges[path])
        result[service] = frozenset(seen)
    return result


def _matches(raw, entry) -> bool:
    return (isinstance(raw, bytes) and len(raw) == entry[0]
            and len(raw) <= rs.MAX_VERSION_BYTES
            and hashlib.sha256(raw).hexdigest() == entry[1])


def _loaded_changes(diff, old_files, new_files, read_old, read_new):
    changes = []
    for change in diff:
        path = change.path
        if rs._non_loaded(path):
            continue
        if path == rs._VERSION_PATH and change.kind == "modified":
            try:
                before, after = read_old(path), read_new(path)
            except (OSError, ValueError, TypeError, RecursionError):
                before = after = None
            if (_matches(before, old_files[path]) and _matches(after, new_files[path])
                    and rs.version_identity_only(before, after)):
                continue
        changes.append(path)
    return changes


def plan(old: Mapping, new: Mapping, *, old_view: DependencyView | None,
         new_view: DependencyView | None, read_old: rs.ReadBytes,
         read_new: rs.ReadBytes) -> ServicePlan:
    """Find affected services; incomplete or unrecognised evidence means all.

    A full fallback is a planning result, not permission to bounce playback.
    The production orchestrator must independently admit each service step.
    """
    old_files, new_files = rs._validated(old), rs._validated(new)
    if old_files is None or new_files is None:
        return ServicePlan(SERVICES, "invalid_manifest")
    diff = [change for change in rs.diff_manifests(old, new)
            if not rs.ma._is_bytecode_cache(change.path)]
    if len(diff) > rs.MAX_CHANGED_PATHS:
        return ServicePlan(SERVICES, "oversized")
    changes = _loaded_changes(diff, old_files, new_files, read_old, read_new)
    if not changes:
        return ServicePlan((), "non_loaded_only")
    before, after = _closures(old_view, old_files), _closures(new_view, new_files)
    if before is None or after is None:
        return ServicePlan(SERVICES, "dependency_unknown")
    affected = {service for service in SERVICES if before[service] != after[service]}
    for path in changes:
        owners = {service for service in SERVICES
                  if path in before[service] or path in after[service]}
        if not owners:
            return ServicePlan(SERVICES, "unmapped_path")
        affected.update(owners)
    return ServicePlan(tuple(service for service in SERVICES if service in affected),
                       "dependency_diff")

@dataclass(frozen=True)
class LoadedBaseline:
    """Caller-verified manifest and reader for the actual loaded service."""
    manifest: Mapping
    view: DependencyView | None
    read: rs.ReadBytes


@dataclass(frozen=True)
class MixedServicePlan:
    """Advisory partition: changed, unproven, or proven unaffected (remainder)."""
    affected: tuple[str, ...]
    unproven: tuple[str, ...]


def plan_loaded(loaded: Mapping[str, LoadedBaseline], new: Mapping, *,
                new_view: DependencyView | None, read_new: rs.ReadBytes) -> MixedServicePlan:
    """Compare each service's loaded generation, not the last applied app build.

    A service omitted from both outputs needs no restart on this evidence.
    Unproven services must not be treated as unchanged or as authorised to bounce.
    The caller must verify live process identity, pin generation data, and apply
    the independent compatibility, ownership and health gates before activation.
    """
    if not isinstance(loaded, Mapping) or set(loaded) - set(SERVICES):
        return MixedServicePlan((), SERVICES)
    affected, unproven = [], []
    for service in SERVICES:
        baseline = loaded.get(service)
        if not isinstance(baseline, LoadedBaseline) or not callable(baseline.read):
            unproven.append(service)
            continue
        verdict = plan(baseline.manifest, new, old_view=baseline.view,
                       new_view=new_view, read_old=baseline.read, read_new=read_new)
        if verdict.reason not in ("dependency_diff", "non_loaded_only"):
            unproven.append(service)
        elif service in verdict.affected:
            affected.append(service)
    return MixedServicePlan(tuple(affected), tuple(unproven))
