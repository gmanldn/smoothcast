"""Selective planning cannot turn partial evidence into release authority."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
from selective_ticket_plan import Ticket, plan  # noqa: E402


def ticket(number, *, green=True, deps=(), paths=None, tests=None):
    return Ticket(number, None if deps is None else frozenset(deps),
                  frozenset({f"src/{number}.py"}) if paths is None else frozenset(paths),
                  frozenset({f"tests/test_{number}.py"}) if tests is None else frozenset(tests),
                  green)


def test_independent_green_after_red():
    result = plan((ticket(1), ticket(2, green=False), ticket(3)), frozenset())
    assert result.eligible == (1, 3)
    assert result.held == ((2, "no positive receipt"),)


@pytest.mark.parametrize("kwargs", [{"deps": (2,)}, {"paths": ("src/2.py",)},
                                   {"tests": ("tests/test_2.py",)}])
def test_withheld_dependency_or_overlap(kwargs):
    result = plan((ticket(1), ticket(2, green=False), ticket(3, **kwargs)), frozenset())
    assert result.eligible == (1,)
    assert result.held[-1][0] == 3


def test_transitive_dependency_and_staged_dependency():
    result = plan((ticket(2, deps=(1,)), ticket(3, deps=(2,))), frozenset({1}))
    assert result.eligible == (2, 3)
    assert not result.held


def test_unknown_dependencies_do_not_invent_evidence():
    result = plan((ticket(1, deps=None), ticket(2)), frozenset())
    assert result.eligible == (2,)
    assert result.held == ((1, "unknown dependencies"),)


@pytest.mark.parametrize("scope", [None, frozenset({"*"})])
def test_unknown_withheld_scope_blocks_inferred_independence(scope):
    result = plan((Ticket(1, frozenset(), scope, frozenset(), False), ticket(2)), frozenset())
    assert not result.eligible
    assert result.held[-1] == (2, "unknown withheld scope: 1")


def test_duplicate_inventory_is_rejected():
    with pytest.raises(ValueError):
        plan((ticket(1), ticket(1)), frozenset())


def test_forward_dependency_is_not_satisfied_by_future_ticket():
    result = plan((ticket(1, deps=(2,)), ticket(2)), frozenset())
    assert result.eligible == (2,)
    assert result.held == ((1, "unresolved dependencies"),)
