"""Selective service update admission: no receiver, process restart or network."""
from dataclasses import replace

import pytest

from upgrade_plan import (MediaHandoff, MediaReady, ServiceStep,
                          admit_prepared_service, admit_service_step)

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


HANDOFF = MediaHandoff(SHA, "nonce-1", "mesh", "load-7-seek-2", "worker-42")
READY = MediaReady(HANDOFF, True, 100.0, 120.0, 20.0)


PREPARED_BASE = replace(BASE, service="mesh")


def prepared(ack=READY, step=PREPARED_BASE, **changes):
    args = dict(expected=HANDOFF, ack=ack, now=101.0, handoff_budget_s=8.0)
    args.update(changes)
    return admit_prepared_service(step, **args)


def test_prepared_control_replacement_can_proceed():
    assert prepared().allowed


@pytest.mark.parametrize("field,value", [
    ("candidate_sha", "b" * 40), ("operation", "nonce-2"),
    ("service", "web"), ("media_epoch", "load-7-seek-3"),
    ("worker_instance", "worker-43"),
])
def test_readiness_cannot_be_reused_for_different_identity(field, value):
    assert prepared(replace(READY, handoff=replace(HANDOFF, **{field: value}))).code == "handoff_identity_changed"


@pytest.mark.parametrize("ack", [None, replace(READY, ready=False), replace(READY, ready=1)])
def test_owner_must_acknowledge_readiness(ack):
    assert prepared(ack).code == "handoff_not_ready"


@pytest.mark.parametrize("changes,code", [
    ({"sampled_at": 99.0}, "allowed"),
    ({"sampled_at": 98.9}, "buffer_unproven"),
    ({"sampled_at": 102.0}, "handoff_expired"),
    ({"expires_at": 109.0}, "handoff_expired"),
    ({"expires_at": float("inf")}, "handoff_expired"),
    ({"buffered_s": 9.0}, "buffer_unproven"),
    ({"buffered_s": float("nan")}, "buffer_unproven"),
])
def test_receipt_covers_fresh_buffer_and_rollback_window(changes, code):
    assert prepared(replace(READY, **changes)).code == code


def test_readiness_does_not_override_casting_or_isolation():
    cast = replace(HANDOFF, service="cast-agent")
    assert prepared(replace(READY, handoff=cast), expected=cast,
                    step=replace(PREPARED_BASE, role="casting", service="cast-agent")).code == "casting_not_idle"
    assert prepared(step=replace(PREPARED_BASE, isolated=False)).code == "service_not_isolated"
    assert prepared(step=replace(PREPARED_BASE, compatible=False)).code == "service_incompatible"
    assert prepared(step=replace(PREPARED_BASE, continuity=False)).code == "continuity_unproven"


@pytest.mark.parametrize("name", [None, "portal", "core", "unknown"])
def test_prepared_readiness_cannot_authorise_another_service(name):
    assert prepared(step=replace(PREPARED_BASE, service=name)).code == "handoff_identity_changed"


@pytest.mark.parametrize("role", ["control", "background"])
def test_named_cast_agent_cannot_evade_idle_fence_by_changing_role(role):
    cast = replace(HANDOFF, service="cast-agent")
    step = replace(BASE, service="cast-agent", role=role)
    assert admit_service_step(step, expected_sha=SHA).code == "invalid_service_view"
    assert prepared(replace(READY, handoff=cast), expected=cast,
                    step=step).code == "invalid_service_view"


def test_matching_but_unknown_service_is_not_restart_authority():
    unknown = replace(HANDOFF, service="unknown")
    assert prepared(replace(READY, handoff=unknown), expected=unknown,
                    step=replace(BASE, service="unknown")).code == "handoff_identity_changed"
