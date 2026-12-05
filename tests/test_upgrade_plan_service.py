"""Selective service update admission: no receiver, process restart or network."""
from dataclasses import replace

import pytest

from upgrade_plan import ServiceStep, admit_service_step

SHA = "a" * 40
BASE = ServiceStep(SHA, "control", True, True, True, False, True, False)


def admit(**changes):
    return admit_service_step(replace(BASE, **changes), expected_sha=SHA)


@pytest.mark.parametrize("idle", [False, None])
def test_casting_never_restarts_during_playback_or_unknown(idle):
    assert admit(role="casting", casting_idle=idle, requires_buffer=True,
                 buffered_s=1000, buffer_age_s=0, handoff_budget_s=2).code == "casting_not_idle"


def test_casting_can_restart_only_after_verified_idle():
    assert admit(role="casting", casting_idle=True).allowed


@pytest.mark.parametrize("role", ["control", "background"])
def test_independent_service_can_advance_during_cast(role):
    assert admit(role=role).allowed


@pytest.mark.parametrize("changes,code", [
    ({"candidate_sha": "b" * 40}, "sha_not_verified"),
    ({"changed": False}, "service_unchanged"),
    ({"isolated": False}, "service_not_isolated"),
    ({"compatible": False}, "service_incompatible"),
    ({"continuity": False}, "continuity_unproven"),
    ({"role": "core"}, "invalid_service_view"),
    ({"casting_idle": 1}, "invalid_service_view"),
    ({"isolated": 1}, "invalid_service_view"),
])
def test_missing_proof_never_authorises_bounce(changes, code):
    result = admit(**changes)
    assert not result.allowed and result.code == code


@pytest.mark.parametrize("buffered,age,budget", [
    (None, 0, 2), (10, None, 2), (10, 0, None),
    (10, 2.01, 2), (10, -1, 2), (10, 0, 0),
    (5, 1, 4), (4, 1, 4), (float("nan"), 0, 2),
    (float("inf"), 0, 2), (True, 0, 2), (10**400, 0, 2),
])
def test_handoff_buffer_must_be_fresh_finite_and_strictly_cover_budget(buffered, age, budget):
    assert admit(requires_buffer=True, buffered_s=buffered,
                 buffer_age_s=age, handoff_budget_s=budget).code == "buffer_unproven"


def test_fresh_buffer_accounts_for_elapsed_time():
    assert admit(requires_buffer=True, buffered_s=8,
                 buffer_age_s=1, handoff_budget_s=5).allowed
