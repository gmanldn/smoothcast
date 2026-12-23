"""Seeded random walk over MediaReservation: the safety invariants hold for any call order."""
import random

import pytest

from upgrade_service_plan import MediaHandoff, MediaReady, MediaReservation, ServiceStep

SHAS = ["a" * 40, "b" * 40, "c" * 40]
EPOCHS = ["e1", "e2"]
WORKER = "w1"


def _step(sha):
    return ServiceStep(candidate_sha=sha, role="casting", changed=True, isolated=True,
                       compatible=True, casting_idle=True, continuity=True, requires_buffer=False,
                       service="cast-agent")


def _clock(rng):
    return rng.choice([rng.uniform(0, 200), float("nan"), float("inf"), -1.0, 1e308, 5.0])


def _walk(seed, steps=400, visited=None):
    rng = random.Random(seed)
    state = MediaReservation(WORKER)
    now = 10.0
    for _ in range(steps):
        before = state
        now = now + rng.choice([0.0, 0.1, 0.5, 0.5, 1.0, 3.0, 3.0, 45.0]) if rng.random() < 0.97 else _clock(rng)
        if state.handoff and rng.random() < 0.04:
            now = state.deadline
        epoch = "e1" if rng.random() < 0.97 else "e2"
        req = state.handoff if state.handoff and rng.random() < 0.7 else MediaHandoff(
            rng.choice(SHAS), str(state.serial + rng.choice([0, 1, 1, 1, 1, 1, 1, 2])), "cast-agent",
            "e1" if rng.random() < 0.95 else "e2", WORKER)
        every = ["prepare", "observe", "ack", "consume", "cancel", "reconcile"]
        likely = {"idle": ["prepare"], "preparing": ["ack", "ack", "observe"],
                  "ready": ["consume", "consume", "observe", "ack"],
                  "activating": ["reconcile", "observe", "consume", "cancel"],
                  "recovery": ["reconcile", "observe"]}[state.phase]
        op = rng.choice(likely) if rng.random() < 0.75 else rng.choice(every)
        verified = rng.choice([True, True, False, 1, "yes", None])
        loaded = rng.choice(SHAS + [None])
        if op == "prepare":
            state = state.prepare(req, previous_sha=rng.choice(SHAS), live_epoch=epoch, now=now,
                                  ttl_s=rng.choice([20.0, 60.0, 120.0, 500.0]), budget_s=rng.choice([5.0, 15.0, 30.0]))
        elif op == "observe":
            state = state.observe(now=now, live_epoch=epoch)
        elif op == "ack":
            ack = MediaReady(req, rng.random() < 0.95, now - rng.choice([0.0, 0.0, 0.5, 3.0, -1.0]),
                             (state.deadline - rng.choice([0.0, 0.5]) if state.handoff and rng.random() < 0.8 else now + rng.choice([1.0, 20.0])), rng.choice([0.0, 40.0, 90.0, 90.0, 90.0]))
            state = state.acknowledge(ack, now=now, live_epoch=epoch)
        elif op == "consume":
            state = state.consume(req, _step(req.candidate_sha), now=now, live_epoch=epoch)
        elif op == "cancel":
            state = state.cancel(req)
        else:
            state = state.reconcile(req, loaded_sha=loaded, continuity_verified=verified)
        _check(before, state, op, req, loaded, verified, now)
        if visited is not None:
            visited.add(state.phase)
            if before.phase in ("activating", "recovery") and state.phase == "idle":
                visited.add("released")
    return state


def _check(before, after, op, req, loaded, verified, now):
    where = f"{op}: {before.phase} -> {after.phase}"
    assert after.serial >= before.serial, where
    assert after.worker_instance == WORKER, where
    if after.phase == "idle":
        assert after.handoff is None and after.receipt is None, where
    else:
        assert after.handoff is not None and after.previous_sha is not None, where
    # An attempt in flight is never silently forgotten or re-armed.
    if before.phase in ("activating", "recovery") and after.phase != before.phase:
        if before.phase == "activating":
            assert after.phase in ("recovery", "idle"), where
        else:
            assert after.phase == "idle", where
        if after.phase == "idle":
            assert op == "reconcile" and verified is True, where
            assert loaded in (before.handoff.candidate_sha, before.previous_sha), where
            assert req == before.handoff, where
    if after.phase == "activating" and before.phase != "activating":
        assert op == "consume" and before.phase == "ready", where
    if after.phase == "recovery" and before.phase not in ("activating", "recovery"):
        pytest.fail(where)
    if after.phase == "ready":
        assert after.receipt is not None, where
        if op in ("ack", "observe"):  # the ops that re-evaluate the clock
            assert 0 <= now - after.receipt.sampled_at <= 2.0, where
            assert now < after.deadline, where
    if op == "prepare" and before.phase == "idle" and after.phase == "preparing":
        assert after.serial == before.serial + 1, where
        assert after.previous_sha != after.handoff.candidate_sha, where
    elif op != "prepare" or before.phase != "idle":
        assert after.serial == before.serial, where


@pytest.mark.parametrize("seed", range(60))
def test_random_walk_keeps_every_reservation_invariant(seed):
    _walk(seed)


def test_the_walk_actually_reaches_every_phase_and_a_release():
    visited = set()
    for seed in range(60):
        _walk(seed, visited=visited)
    assert {"idle", "preparing", "ready", "activating", "recovery", "released"} <= visited, visited


@pytest.mark.parametrize("bad", [10**400, -(10**400), float("nan"), float("inf"), True, "5", None])
def test_hostile_clock_values_never_raise_or_advance(bad):
    state = MediaReservation(WORKER)
    req = MediaHandoff(SHAS[0], "1", "cast-agent", "e1", WORKER)
    held = state.prepare(req, previous_sha=SHAS[1], live_epoch="e1", now=10.0, ttl_s=60.0, budget_s=15.0)
    assert held.phase == "preparing"
    assert state.prepare(req, previous_sha=SHAS[1], live_epoch="e1", now=bad, ttl_s=60.0, budget_s=15.0) is state
    after = held.observe(now=bad, live_epoch="e1")
    assert after.phase == "idle"


def test_activating_reservation_at_its_exact_deadline_goes_to_recovery_not_idle():
    req = MediaHandoff(SHAS[0], "1", "cast-agent", "e1", WORKER)
    state = MediaReservation(WORKER).prepare(
        req, previous_sha=SHAS[1], live_epoch="e1", now=10.0, ttl_s=60.0, budget_s=15.0)
    ack = MediaReady(req, True, 11.0, 70.0, 90.0)
    state = state.acknowledge(ack, now=11.0, live_epoch="e1")
    state = state.consume(req, _step(SHAS[0]), now=11.0, live_epoch="e1")
    assert state.phase == "activating"
    assert state.observe(now=state.deadline, live_epoch="e1").phase == "recovery"
