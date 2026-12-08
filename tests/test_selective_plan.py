from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from selective_plan import Receipt, Ticket, plan  # noqa: E402

BASE, A, B, C, HEAD = (c * 40 for c in "abcde")
DIGEST = "f" * 64
ORDER = [BASE, A, B, C, HEAD]


def ancestor(old, new):
    return old in ORDER and new in ORDER and ORDER.index(old) <= ORDER.index(new)


def ticket(n, sha, path, *, deps=(), passed=True):
    return Ticket(n, sha, DIGEST, frozenset({path}), frozenset(deps), True,
                  Receipt(sha, HEAD, DIGEST, 123, passed),
                  frozenset({f"tests/test_{n}.py"}))


def run(*items, staged=()):
    return plan(BASE, HEAD, list(items), already_staged=frozenset(staged), is_ancestor=ancestor)


def test_green_after_unverified_ticket_is_independently_selected():
    a, b, c = ticket(9, A, "src/a.py"), ticket(2, B, "src/b.py", passed=False), ticket(1, C, "src/c.py")
    result = run(a, b, c)
    assert result.selected == (9, 1)
    assert set(result.held) == {2}
    assert result.base == BASE and result.snapshot == HEAD


@pytest.mark.parametrize("change", ["dependency", "overlap", "unreviewed", "stale", "missing"])
def test_later_ticket_is_held_when_independence_or_receipt_is_not_proven(change):
    a, b, c = ticket(1, A, "src/a.py"), ticket(2, B, "src/b.py", passed=False), ticket(3, C, "src/c.py")
    if change == "dependency":
        c = replace(c, dependencies=frozenset({2}))
    elif change == "overlap":
        c = replace(c, paths=b.paths)
    elif change == "unreviewed":
        c = replace(c, dependencies_reviewed=False)
    elif change == "stale":
        c = replace(c, receipt=replace(c.receipt, snapshot=B))
    else:
        c = replace(c, receipt=None)
    result = run(a, b, c)
    assert result.selected == (1,)
    assert set(result.held) == {2, 3}


def test_reviewed_dependency_on_accepted_or_previously_staged_ticket_is_valid():
    a, b = ticket(9, A, "src/a.py", deps=(7,)), ticket(2, B, "src/a.py", deps=(9,))
    assert run(a, b, staged=(7,)).selected == (9, 2)
    assert not run(a, b).selected


def test_unknown_path_scope_blocks_later_changes():
    a = replace(ticket(1, A, "src/a.py"), paths=frozenset())
    b = ticket(2, B, "src/b.py")
    assert run(a, b).selected == ()
    assert "unknown scope" in run(a, b).held[2]


def test_unknown_forward_dependency_and_cycle_never_become_eligible():
    a, b = ticket(1, A, "src/a.py", deps=(2,)), ticket(2, B, "src/b.py", deps=(1,))
    assert not run(a, b).selected
    assert not run(replace(a, dependencies=frozenset({999}))).selected


def test_duplicate_and_nonchronological_inventory_is_rejected():
    a, b = ticket(1, A, "src/a.py"), ticket(2, B, "src/b.py")
    for items in ((a, a), (b, a), (a, replace(b, source=A))):
        with pytest.raises(ValueError):
            run(*items)
    with pytest.raises(ValueError):
        run(a, staged=(1,))


@pytest.mark.parametrize("field,value", [("source", B), ("acceptance", "0" * 64), ("run_id", 0), ("passed", False)])
def test_receipt_must_match_every_identity(field, value):
    a = ticket(1, A, "src/a.py")
    assert not run(replace(a, receipt=replace(a.receipt, **{field: value}))).selected


def test_disjoint_paths_with_shared_affected_test_are_held():
    a = ticket(1, A, "src/a.py", passed=False)
    b = replace(ticket(2, B, "src/b.py"), affected_tests=a.affected_tests)
    c = ticket(3, C, "src/c.py")
    result = run(a, b, c)
    assert result.selected == (3,)
    assert "overlap with withheld affected tests" in result.held[2]


@pytest.mark.parametrize("scope", [None, frozenset({"*"}), frozenset({""})])
def test_unknown_affected_scope_blocks_later_inference(scope):
    a = replace(ticket(1, A, "src/a.py"), affected_tests=scope)
    result = run(a, ticket(2, B, "src/b.py"))
    assert result.selected == ()
    assert "affected-test scope" in result.held[1]
    assert "unknown scope" in result.held[2]


def test_reviewed_empty_affected_scope_is_distinct_from_unknown():
    a = replace(ticket(1, A, "docs/readme.md"), affected_tests=frozenset())
    assert run(a).selected == (1,)


@pytest.mark.parametrize("withheld,later", [
    ("src/module", "src/module/part.py"),
    ("src/module/part.py", "src/module"),
    ("src/module", "src/module/deep/part.py"),
])
def test_file_directory_overlap_holds_only_conflicting_ticket(withheld, later):
    a = ticket(1, A, withheld, passed=False)
    b = ticket(2, B, later)
    c = ticket(3, C, "src/module_extra/part.py")
    result = run(a, b, c)
    assert result.selected == (3,)
    assert "overlap with withheld source" in result.held[2]
    assert later in result.held[2]


def test_sibling_files_under_common_directory_are_independent():
    a = ticket(1, A, "src/module/a.py", passed=False)
    b = ticket(2, B, "src/module/b.py")
    assert run(a, b).selected == (2,)


def test_selected_file_directory_change_does_not_block_reviewed_successor():
    a = ticket(1, A, "src/module")
    b = ticket(2, B, "src/module/part.py", deps=(1,))
    assert run(a, b).selected == (1, 2)

