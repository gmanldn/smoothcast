"""Deterministic fault exploration of the casting-owner update reservation."""
from dataclasses import replace
from itertools import product

import pytest

from upgrade_plan import MediaHandoff, MediaReady, MediaReservation, ServiceStep

SHA, OLD = "a" * 40, "b" * 40
STEP = ServiceStep(SHA, "control", True, True, True, False, True, True, service="mesh")
REQUEST = MediaHandoff(SHA, "1", "mesh", "epoch-1", "worker-1")


def prepare(state=None, request=REQUEST, **kw):
    args = dict(previous_sha=OLD, live_epoch="epoch-1", now=100, ttl_s=30, budget_s=8)
    args.update(kw)
    return (state or MediaReservation("worker-1")).prepare(request, **args)


def ack(state, *, now=101, **kw):
    args = dict(handoff=REQUEST, ready=True, sampled_at=101, expires_at=125, buffered_s=20)
    args.update(kw)
    return state.acknowledge(MediaReady(**args), now=now, live_epoch="epoch-1")


def consume(state, step=STEP, *, now=102, request=REQUEST):
    return state.consume(request, step, now=now, live_epoch="epoch-1")


@pytest.mark.parametrize("change", [
    {"operation": "0"}, {"operation": "2"}, {"worker_instance": "other"},
    {"media_epoch": "other"}, {"candidate_sha": "bad"}, {"service": ""}, {"service": "unknown"},
])
def test_prepare_is_worker_sequence_epoch_bound(change):
    assert prepare(request=replace(REQUEST, **change)).phase == "idle"


@pytest.mark.parametrize("change", [
    {"previous_sha": SHA}, {"previous_sha": None}, {"ttl_s": 121},
    {"ttl_s": 8}, {"budget_s": 0}, {"now": float("nan")}, {"now": 1e300},
    {"budget_s": True}, {"ttl_s": float("inf")},
])
def test_prepare_rejects_invalid_deadlines_or_baseline(change):
    assert prepare(**change).phase == "idle"


def test_consume_once_and_rollback_reconciliation():
    state = ack(prepare())
    assert state.phase == "ready"
    committed = consume(state)
    assert committed.phase == "activating" and committed.receipt is None
    assert consume(committed) is committed
    assert committed.cancel(REQUEST) is committed
    assert prepare(committed) is committed
    uncertain = committed.observe(now=131, live_epoch="epoch-2")
    assert uncertain.phase == "recovery"
    assert uncertain.reconcile(REQUEST, loaded_sha=OLD, continuity_verified=False).phase == "recovery"
    assert uncertain.reconcile(REQUEST, loaded_sha="c" * 40, continuity_verified=True).phase == "recovery"
    cleared = uncertain.reconcile(REQUEST, loaded_sha=OLD, continuity_verified=True)
    assert cleared.phase == "idle" and cleared.serial == 1
    assert prepare(cleared) is cleared  # replay cannot acquire a second hold
    assert prepare(cleared, replace(REQUEST, operation="2")).phase == "preparing"


def test_degraded_buffer_revokes_and_old_ready_cannot_rearm():
    state = ack(prepare())
    state = ack(state, now=102, sampled_at=102, ready=False)
    assert state.phase == "preparing" and state.receipt is None
    assert ack(state, now=102) == state
    assert consume(state) == state
    assert ack(state, now=103, sampled_at=103).phase == "ready"


@pytest.mark.parametrize("change", [
    {"sampled_at": 99}, {"sampled_at": 102}, {"expires_at": 131},
    {"expires_at": 109}, {"buffered_s": 8}, {"buffered_s": float("nan")},
    {"handoff": replace(REQUEST, operation="2")},
])
def test_invalid_readiness_never_arms(change):
    assert ack(prepare(), **change).phase == "preparing"


@pytest.mark.parametrize("step", [replace(STEP, role="casting"), replace(STEP, isolated=False),
                                 replace(STEP, compatible=False), replace(STEP, continuity=False)])
def test_consumption_rechecks_structural_fences(step):
    assert consume(ack(prepare()), step).phase == "ready"


def test_expiry_seek_and_clock_regression_fail_closed():
    state = ack(prepare())
    assert consume(state, now=104).phase == "preparing"
    assert state.observe(now=102, live_epoch="epoch-2").phase == "idle"
    assert state.observe(now=100, live_epoch="epoch-1").phase == "idle"
    assert state.observe(now=130, live_epoch="epoch-1").phase == "idle"
    assert consume(state, now=102, request=replace(REQUEST, service="web")) == state


def test_exhaustive_reordered_fault_sequences():
    """Explore 6^6 traces; old operation never has two activation edges."""
    actions = (
        lambda s: ack(s), lambda s: consume(s), lambda s: s.cancel(REQUEST),
        lambda s: s.observe(now=131, live_epoch="epoch-1"),
        lambda s: s.observe(now=102, live_epoch="epoch-2"),
        lambda s: s.reconcile(REQUEST, loaded_sha=SHA, continuity_verified=True),
    )
    for trace in product(actions, repeat=6):
        state, attempts = prepare(), 0
        for action in trace:
            before = state
            state = action(state)
            attempts += before.phase == "ready" and state.phase == "activating"
            assert state.serial == 1 and attempts <= 1
            if before.phase in ("activating", "recovery"):
                assert state.phase in ("activating", "recovery", "idle")
            if state.phase == "idle":
                assert prepare(state) is state
            assert state.receipt is None or state.phase == "ready"


def test_conflicting_same_tick_ack_revokes_and_cannot_rearm():
    state = ack(prepare())
    assert ack(state) == state
    state = ack(state, ready=False)
    assert state.phase == "preparing" and state.receipt is None
    assert ack(state) == state
    assert consume(state) == state


def test_ready_expires_before_the_reserved_budget_is_exhausted():
    state = ack(prepare(), buffered_s=9.5)
    assert state.phase == "ready"
    assert state.observe(now=102.5, live_epoch="epoch-1").phase == "preparing"



def test_consume_does_not_spend_mesh_reservation_on_portal():
    state = ack(prepare())
    assert state.phase == "ready"
    assert consume(state, replace(STEP, service="portal")) == state
    assert consume(state, replace(STEP, service=None)) == state
    assert consume(state).phase == "activating"
