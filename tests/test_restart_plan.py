"""Ordered restart plan and per-service generations (#8232)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import restart_plan as rp
import service_restart_scope as srs


def scope(*affected: str, reason: str = "dependency_diff") -> srs.ServicePlan:
    return srs.ServicePlan(tuple(affected), reason)


def test_no_affected_services_is_empty_and_generations_unchanged():
    plan = rp.build(scope(reason="non_loaded_only"), {"core": 4})
    assert plan.steps == ()
    assert plan.generations["core"] == 4 and plan.generations["portal"] == 0
    assert plan.reason == "non_loaded_only"


def test_steps_follow_fixed_order_regardless_of_input_order():
    plan = rp.build(scope("updater", "portal", "cast-agent"), {})
    assert [s.service for s in plan.steps] == ["portal", "cast-agent", "updater"]


def test_only_affected_generations_bump():
    plan = rp.build(scope("mesh"), {"mesh": 2, "core": 7})
    assert plan.steps == (rp.RestartStep("mesh", 2, 3),)
    assert plan.generations["mesh"] == 3
    assert plan.generations["core"] == 7


def test_full_fallback_restarts_everything_in_order():
    plan = rp.build(scope(*srs.SERVICES, reason="dependency_unknown"), {})
    assert tuple(s.service for s in plan.steps) == rp.RESTART_ORDER
    assert all(s.to_generation == 1 for s in plan.steps)


def test_deterministic_and_does_not_mutate_input():
    gens = {"core": 1}
    first = rp.build(scope("core", "portal"), gens)
    assert first == rp.build(scope("portal", "core"), gens)
    assert gens == {"core": 1}


@pytest.mark.parametrize("bad", [-1, True, 1.5, "2", None])
def test_invalid_generation_rejected(bad):
    with pytest.raises(ValueError):
        rp.build(scope("core"), {"portal": bad})


def test_unknown_service_rejected():
    with pytest.raises(ValueError):
        rp.build(scope("bogus"), {})
    with pytest.raises(ValueError):
        rp.build(scope("core"), {"bogus": 1})


def test_order_covers_exactly_the_known_services():
    assert sorted(rp.RESTART_ORDER) == sorted(srs.SERVICES)
