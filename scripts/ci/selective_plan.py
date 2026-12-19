"""Conservative selective candidate planning; never writes a branch.

Inputs are a complete, first-parent-ordered inventory of integrated tickets
since the staging base, and already-validated acceptance receipts. A plan is
not a qualification receipt. The combined candidate must be tested separately.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Receipt:
    source: str
    snapshot: str
    acceptance: str
    run_id: int
    passed: bool


@dataclass(frozen=True)
class Ticket:
    issue: int
    source: str
    acceptance: str
    paths: frozenset[str]
    dependencies: frozenset[int]
    dependencies_reviewed: bool
    receipt: Receipt | None = None
    affected_tests: frozenset[str] | None = None


@dataclass(frozen=True)
class Plan:
    base: str
    snapshot: str
    selected: tuple[int, ...]
    held: dict[int, str]


def _valid_path(path: str) -> bool:
    return (bool(path) and not path.startswith("/") and "\\" not in path
            and all(part not in ("", ".", "..", ".git") for part in path.split("/"))
            and all(ord(c) >= 32 for c in path))


def _parents(path: str) -> set[str]:
    parts = path.split("/")
    return {"/".join(parts[:i]) for i in range(1, len(parts))}


def plan(base: str, snapshot: str, inventory: list[Ticket], *,
         already_staged: frozenset[int], is_ancestor: Callable[[str, str], bool]) -> Plan:
    """Select in supplied integration order, never using issue number as chronology.

    The already_staged set must come from a verified base inventory, not a label.
    The caller must account for every integrated source change and must establish
    dependencies with reviewed provenance, including transitive affected-test scope.
    Path and affected-test overlap are additional fences,
    not proof that disjoint changes are independent. Unknown scope blocks all
    later tickets because independence cannot be demonstrated.
    """
    if not _SHA.fullmatch(base) or not _SHA.fullmatch(snapshot):
        raise ValueError("invalid base or snapshot identity")
    if not is_ancestor(base, snapshot):
        raise ValueError("base must be an ancestor of the reviewed snapshot")
    ids = [item.issue for item in inventory]
    if (any(type(n) is not int or n <= 0 for n in (*ids, *already_staged))
            or len(set(ids)) != len(ids) or set(ids) & already_staged):
        raise ValueError("duplicate or invalid ticket inventory")
    if len({item.source for item in inventory}) != len(inventory):
        raise ValueError("a source commit cannot be split into independent tickets")
    selected: list[int] = []
    accepted = set(already_staged)
    held: dict[int, str] = {}
    blocked_paths: set[str] = set()
    blocked_parents: set[str] = set()
    blocked_tests: set[str] = set()
    unknown_scope = False
    previous = base
    for item in inventory:
        receipt = item.receipt
        valid_paths = bool(item.paths) and all(_valid_path(path) for path in item.paths)
        tests = item.affected_tests
        valid_tests = tests is not None and all(
            test.strip() and test != "*" and all(ord(c) >= 32 for c in test)
            for test in tests
        )
        valid_scope = valid_paths and valid_tests
        overlap = ({path for path in item.paths
                    if path in blocked_paths or path in blocked_parents
                    or _parents(path) & blocked_paths} if valid_paths else set())
        if (not _SHA.fullmatch(item.source) or item.source == previous
                or not is_ancestor(previous, item.source) or not is_ancestor(item.source, snapshot)):
            raise ValueError("inventory is not in integrated source order")
        previous = item.source
        if not valid_paths:
            reason = "unknown or invalid changed-path scope"
        elif not valid_tests:
            reason = "unknown or invalid affected-test scope"
        elif unknown_scope:
            reason = "earlier change has unknown scope"
        elif item.dependencies_reviewed is not True:
            reason = "dependency review missing"
        elif item.dependencies - accepted:
            reason = "dependencies not staged: " + ",".join(map(str, sorted(item.dependencies - accepted)))
        elif overlap:
            reason = "overlap with withheld source: " + ",".join(sorted(overlap))
        elif tests is not None and tests & blocked_tests:
            reason = "overlap with withheld affected tests: " + ",".join(sorted(tests & blocked_tests))
        elif (not _DIGEST.fullmatch(item.acceptance) or receipt is None or receipt.passed is not True
              or type(receipt.run_id) is not int or receipt.run_id <= 0
              or receipt.source != item.source or receipt.snapshot != snapshot
              or receipt.acceptance != item.acceptance):
            reason = "missing, stale or non-passing acceptance receipt"
        else:
            selected.append(item.issue)
            accepted.add(item.issue)
            continue
        held[item.issue] = reason
        if valid_scope and tests is not None:
            blocked_paths.update(item.paths)
            for path in item.paths:
                blocked_parents.update(_parents(path))
            blocked_tests.update(tests)
        else:
            unknown_scope = True
    return Plan(base, snapshot, tuple(selected), held)
