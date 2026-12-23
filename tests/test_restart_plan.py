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


@pytest.mark.parametrize("idle", [False, None, 1, "true"])
def test_mixed_plan_does_not_block_independent_work_on_active_or_unknown_cast(idle):
    changed = srs.MixedServicePlan(("core", "portal", "cast-agent"), ("mesh",))
    generations = {"core": 5, "portal": 8, "cast-agent": 2}
    result = rp.build_mixed(changed, generations, casting_idle=idle)
    assert result.steps == (rp.RestartStep("portal", 8, 9), rp.RestartStep("core", 5, 6))
    assert result.deferred == (rp.DeferredStep("mesh", "scope_unproven"),
                               rp.DeferredStep("cast-agent", "casting_not_idle"))
    assert generations == {"core": 5, "portal": 8, "cast-agent": 2}


@pytest.mark.parametrize("missing", [None, False, -1, "3"])
def test_mixed_plan_never_invents_a_loaded_generation(missing):
    result = rp.build_mixed(srs.MixedServicePlan(("portal", "discovery"), ()),
                            {"portal": missing, "discovery": 0}, casting_idle=True)
    assert result.steps == (rp.RestartStep("discovery", 0, 1),)
    assert result.deferred == (rp.DeferredStep("portal", "generation_unproven"),)
    assert rp.build_mixed(srs.MixedServicePlan(("portal",), ()), {},
                          casting_idle=True).deferred == result.deferred


def test_mixed_plan_after_acknowledgement_only_proposes_remaining_idle_cast():
    generations = {"portal": 9, "core": 6, "cast-agent": 2}
    result = rp.build_mixed(srs.MixedServicePlan(("cast-agent",), ()), generations,
                            casting_idle=True)
    assert result == rp.MixedRestartPlan((rp.RestartStep("cast-agent", 2, 3),), ())
    assert rp.build_mixed(srs.MixedServicePlan((), ()), generations,
                          casting_idle=True) == rp.MixedRestartPlan((), ())


@pytest.mark.parametrize("changed,unproven", [
    (("portal",), ("portal",)), (("unknown",), ()), ((), ("unknown",)),
    (("portal", "portal"), ()), ((), ("mesh", "mesh")),
])
def test_mixed_plan_rejects_contradictory_scope(changed, unproven):
    with pytest.raises(ValueError, match="scope"):
        rp.build_mixed(srs.MixedServicePlan(changed, unproven), {}, casting_idle=True)
