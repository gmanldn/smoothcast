"""Pure ordered restart plan with per-service generations (#8232).

Turns an advisory ``service_restart_scope.ServicePlan`` into deterministic
restart steps. Not wired into the updater and not activation authority: the
orchestrator must still admit each step independently.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import service_restart_scope as srs

# Edge services first, the playback-owning cast-agent late, core after it, and
# the updater last because it drives the restart sequence.
RESTART_ORDER = ("discovery", "mesh", "portal", "cast-agent", "core", "updater")
assert sorted(RESTART_ORDER) == sorted(srs.SERVICES)


@dataclass(frozen=True)
class RestartStep:
    service: str
    from_generation: int
    to_generation: int


@dataclass(frozen=True)
class RestartPlan:
    steps: tuple[RestartStep, ...]
    generations: Mapping[str, int]  # generation of every service after the plan
    reason: str


def _generation(generations: Mapping[str, int], service: str) -> int:
    value = generations.get(service, 0)
    if type(value) is not int or value < 0:
        raise ValueError(f"invalid generation for {service!r}")
    return value


def build(scope: srs.ServicePlan, generations: Mapping[str, int]) -> RestartPlan:
    """Order the affected services and bump only their generations.

    Unknown service names in ``scope`` or ``generations`` raise ValueError;
    unaffected services keep their generation untouched.
    """
    unknown = (set(scope.affected) | set(generations)) - set(RESTART_ORDER)
    if unknown:
        raise ValueError(f"unknown services: {sorted(unknown)}")
    current = {service: _generation(generations, service) for service in RESTART_ORDER}
    steps = tuple(RestartStep(service, current[service], current[service] + 1)
                  for service in RESTART_ORDER if service in scope.affected)
    after = dict(current)
    after.update({step.service: step.to_generation for step in steps})
    return RestartPlan(steps, after, scope.reason)


@dataclass(frozen=True)
class DeferredStep:
    service: str
    reason: str


@dataclass(frozen=True)
class MixedRestartPlan:
    steps: tuple[RestartStep, ...]
    deferred: tuple[DeferredStep, ...]


def build_mixed(scope: srs.MixedServicePlan, generations: Mapping[str, int], *,
                casting_idle: bool | None) -> MixedRestartPlan:
    """Propose independent work; never treat a proposal as a loaded generation.

    A busy or unobserved casting owner is not a global update lock. Scope
    and generation evidence are separate from live isolation, compatibility,
    continuity, quorum and ownership admission, which remain mandatory for
    every proposed step immediately before activation.
    """
    if (not isinstance(scope, srs.MixedServicePlan)
            or not isinstance(generations, Mapping)
            or set(generations) - set(RESTART_ORDER)
            or not isinstance(scope.affected, tuple)
            or not isinstance(scope.unproven, tuple)):
        raise ValueError("invalid mixed restart plan")
    affected, unproven = set(scope.affected), set(scope.unproven)
    if ((affected | unproven) - set(RESTART_ORDER) or affected & unproven
            or len(affected) != len(scope.affected)
            or len(unproven) != len(scope.unproven)):
        raise ValueError("invalid mixed restart scope")
    steps, deferred = [], []
    for service in RESTART_ORDER:
        if service in unproven:
            deferred.append(DeferredStep(service, "scope_unproven"))
        elif service in affected:
            generation = generations.get(service)
            if type(generation) is not int or generation < 0:
                deferred.append(DeferredStep(service, "generation_unproven"))
            elif service == "cast-agent" and casting_idle is not True:
                deferred.append(DeferredStep(service, "casting_not_idle"))
            else:
                steps.append(RestartStep(service, generation, generation + 1))
    return MixedRestartPlan(tuple(steps), tuple(deferred))
