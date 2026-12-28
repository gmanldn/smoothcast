"""Takeover of a stuck cast, per TV, on a fake clock (#8818 slice 1)."""
from __future__ import annotations

import pytest

import cast_intent as ci
import cast_takeover as ct
from cast_intent import Intent, IntentReducer
from cast_takeover import DISCARD, RECONCILE, START, TakeoverPolicy


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def policy(clock):
    return TakeoverPolicy(clock=clock)


def cast(n, tv="tv"):
    return Intent("room", ci.CAST_NOW, f"c{n}", tv, f"s{n}", 0, n)


def kinds(effects):
    return [effect.kind for effect in effects]


def start(effects):
    [effect] = [effect for effect in effects if effect.kind == START]
    return effect


def view(policy, tv="tv"):
    return policy.view("room", tv)


def jumped(policy, clock):
    """Cast 1 stuck, cast 2 on the TV; both handles."""
    a = start(policy.admit(cast(1))).cast
    policy.admit(cast(2))
    clock.now += ct.STUCK_AFTER
    return a, start(policy.tick("room", "tv")).cast


def test_first_cast_takes_an_idle_tv_without_a_cooldown(policy):
    effect = start(policy.admit(cast(1)))
    assert effect.cast.intent == cast(1) and effect.displaced is None
    assert view(policy).cooldown_in == 0
    assert policy.next_deadline("room", "tv") is None


def test_second_caster_waits_with_a_countdown_then_jumps_a_stuck_cast(policy, clock):
    a = start(policy.admit(cast(1))).cast
    clock.now += 3
    assert policy.admit(cast(2)) == ()
    assert view(policy).waiting == cast(2) and view(policy).takeover_in == 7
    assert policy.next_deadline("room", "tv") == 1010
    clock.now = 1009.999
    assert policy.tick("room", "tv") == () and not view(policy).stuck
    clock.now = 1010
    effect = start(policy.tick("room", "tv"))
    assert effect.cast.intent == cast(2) and effect.displaced == a and effect.primed
    assert view(policy).primed == cast(1) and not view(policy).play_now
    assert view(policy).cooldown_in == ct.COOLDOWN
    assert policy.holds(cast(1))  # preparation keeps running


def test_an_already_stuck_cast_is_jumped_at_once(policy, clock):
    policy.admit(cast(1))
    clock.now += 60
    assert view(policy).stuck
    assert start(policy.admit(cast(2))).primed


def test_cast_confirmed_in_time_is_replaced_normally_and_never_primed(policy, clock):
    a = start(policy.admit(cast(1))).cast
    policy.admit(cast(2))
    clock.now += 9.5  # binary-exact
    effects = policy.confirmed(a)
    assert kinds(effects) == [START, DISCARD] and not start(effects).primed
    assert view(policy).primed is None and view(policy).cooldown_in == ct.COOLDOWN


def test_confirmed_cast_with_nobody_waiting_is_never_stuck(policy, clock):
    a = start(policy.admit(cast(1))).cast
    assert policy.confirmed(a) == ()
    clock.now += 100
    assert policy.tick("room", "tv") == ()
    assert view(policy).playing and not view(policy).stuck


def test_confirmation_on_the_deadline_is_late_even_before_tick(policy, clock):
    a = start(policy.admit(cast(1))).cast
    policy.admit(cast(2))
    clock.now += ct.STUCK_AFTER
    effects = policy.confirmed(a)
    assert kinds(effects) == [START, RECONCILE]
    assert effects[1].late == a and effects[1].cast == effects[0].cast
    assert view(policy).primed == cast(1) and not view(policy).playing


def test_cooldown_limits_alternating_casts_and_newest_waiting_wins(policy, clock):
    a = start(policy.admit(cast(1))).cast
    policy.confirmed(a)
    b = start(policy.admit(cast(2))).cast
    policy.confirmed(b)
    clock.now += 1
    assert policy.admit(cast(3)) == ()
    assert view(policy).takeover_in == 14
    replaced = policy.admit(cast(4))
    assert [e.cast.intent for e in replaced] == [cast(3)] and kinds(replaced) == [DISCARD]
    clock.now += 13.5
    assert policy.tick("room", "tv") == ()
    clock.now = 1015
    assert start(policy.tick("room", "tv")).cast.intent == cast(4)


@pytest.mark.parametrize("idle_by", ["stop", "failed", "ended"])
def test_cooldown_survives_the_tv_going_idle(policy, clock, idle_by):
    a = start(policy.admit(cast(1))).cast
    policy.confirmed(a)
    b = start(policy.admit(cast(2))).cast  # takeover
    if idle_by == "stop":
        policy.stop("room", "tv")
    else:
        getattr(policy, idle_by)(b)
    clock.now += 1
    c = start(policy.admit(cast(3))).cast  # an idle TV starts at once
    policy.confirmed(c)
    clock.now += 4
    assert policy.admit(cast(4)) == () and view(policy).takeover_in == 10
    clock.now += 10
    assert start(policy.tick("room", "tv")).cast.intent == cast(4)


def test_repeated_admission_of_a_held_command_is_ignored(policy):
    policy.admit(cast(1))
    assert policy.admit(cast(1)) == () and view(policy).waiting is None


def test_stop_during_cooldown_clears_everything_and_starts_nothing(policy, clock):
    jumped(policy, clock)
    policy.admit(cast(3))
    effects = policy.stop("room", "tv")
    assert kinds(effects) == [DISCARD] * 3
    after = view(policy)
    assert after.current is None and after.waiting is None and after.primed is None
    assert after.cooldown_in == ct.COOLDOWN and not policy.holds(cast(1))
    assert policy.next_deadline("room", "tv") is None
    assert start(policy.admit(cast(4))).cast.intent == cast(4)  # idle: starts at once


def test_late_outcomes_from_a_jumped_cast_change_nothing_current(policy, clock):
    a, b = jumped(policy, clock)
    before = view(policy)
    assert policy.failed(a) == policy.stopped(a) == policy.ended(a) == ()
    [effect] = policy.confirmed(a)
    assert (effect.kind, effect.cast, effect.late) == (RECONCILE, b, a)
    assert view(policy) == before


def test_late_confirmation_after_stop_asks_to_reconcile_to_nothing(policy, clock):
    a, _ = jumped(policy, clock)
    policy.stop("room", "tv")
    [effect] = policy.confirmed(a)
    assert effect.kind == RECONCILE and effect.cast is None
    assert view(policy).current is None and view(policy).primed is None


@pytest.mark.parametrize("event", ["failed", "stopped"])
def test_primed_cast_returns_when_the_second_fails_or_is_stopped(policy, clock, event):
    a, b = jumped(policy, clock)
    effects = getattr(policy, event)(b)
    effect = start(effects)
    assert effect.cast.intent == cast(1) and effect.cast.attempt != a.attempt
    assert view(policy).primed is None and view(policy).current == effect.cast
    # The old attempt's LOAD is still fenced off after the jump back.
    assert policy.failed(a) == ()
    assert kinds(policy.confirmed(a)) == [RECONCILE] and not view(policy).playing


def test_preparation_failure_of_the_second_cast_also_returns_the_first(policy, clock):
    jumped(policy, clock)
    assert start(policy.preparation_failed(cast(2))).cast.intent == cast(1)


def test_a_waiting_cast_wins_over_the_primed_one(policy, clock):
    _, b = jumped(policy, clock)
    policy.admit(cast(3))
    c = start(policy.failed(b)).cast
    assert c.intent == cast(3) and view(policy).primed == cast(1)
    assert start(policy.failed(c)).cast.intent == cast(1)


def test_ready_primed_cast_never_takes_a_playing_tv_by_itself(policy, clock):
    _, b = jumped(policy, clock)
    policy.confirmed(b)
    assert policy.ready(cast(1)) == ()
    assert view(policy).play_now
    clock.now += 100
    assert policy.tick("room", "tv") == () and view(policy).current == b


def test_natural_end_offers_but_never_starts_the_primed_cast(policy, clock):
    _, b = jumped(policy, clock)
    policy.confirmed(b)
    policy.ready(cast(1))
    assert kinds(policy.ended(b)) == [DISCARD]
    assert view(policy).current is None and view(policy).play_now
    # A later, unrelated failure does not bring it back either.
    c = start(policy.admit(cast(3))).cast
    assert kinds(policy.failed(c)) == [DISCARD] and view(policy).primed == cast(1)
    assert start(policy.play_now("room", "tv")).cast.intent == cast(1)


def test_play_now_needs_readiness_and_waits_out_the_cooldown(policy, clock):
    _, b = jumped(policy, clock)
    policy.confirmed(b)
    assert policy.play_now("room", "tv") == () and view(policy).primed == cast(1)
    policy.ready(cast(1))
    assert policy.play_now("room", "tv") == ()
    assert view(policy).waiting == cast(1) and view(policy).takeover_in == ct.COOLDOWN
    clock.now += ct.COOLDOWN
    effect = start(policy.tick("room", "tv"))
    assert effect.cast.intent == cast(1) and effect.displaced == b and not effect.primed


def test_a_newer_stuck_cast_replaces_the_primed_one(policy, clock):
    jumped(policy, clock)
    policy.admit(cast(3))
    clock.now += ct.COOLDOWN
    effects = policy.tick("room", "tv")
    assert [e.cast.intent for e in effects if e.kind == DISCARD] == [cast(1)]
    assert view(policy).primed == cast(2) and not policy.holds(cast(1))


def test_primed_cast_expires_and_cannot_return(policy, clock):
    _, b = jumped(policy, clock)
    policy.confirmed(b)
    assert policy.next_deadline("room", "tv") == clock.now + ct.PRIMED_TTL
    clock.now += ct.PRIMED_TTL
    assert view(policy).primed is None and not policy.holds(cast(1))
    assert kinds(policy.failed(b)) == [DISCARD, DISCARD]
    assert view(policy).current is None


def test_a_second_tv_is_unaffected(policy, clock):
    jumped(policy, clock)
    other = start(policy.admit(cast(9, "den"))).cast
    assert view(policy, "den").cooldown_in == 0 and view(policy, "den").primed is None
    assert policy.confirmed(other) == ()
    policy.stop("room", "den")
    assert view(policy).primed == cast(1)


def test_capacity_and_input_validation(clock):
    policy = TakeoverPolicy(clock=clock, max_targets=1)
    policy.admit(cast(1))
    assert kinds(policy.admit(cast(2, "den"))) == [ct.CAPACITY]
    policy.stop("room", "tv")
    assert kinds(policy.admit(cast(2, "den"))) == [START]
    # An idle TV that is only cooling down gives up its place once that ends.
    clock.now += ct.STUCK_AFTER
    assert start(policy.admit(cast(3, "den"))).displaced is not None
    policy.stop("room", "den")
    assert kinds(policy.admit(cast(4))) == [ct.CAPACITY]
    clock.now += ct.COOLDOWN
    assert kinds(policy.admit(cast(4))) == [START]
    with pytest.raises(ValueError):
        policy.admit(Intent("room", ci.STOP, "x", "tv"))
    with pytest.raises(ValueError):
        TakeoverPolicy(max_targets=0)


@pytest.mark.parametrize("uncertain", [False, True])
def test_jump_frees_the_dispatch_slot_without_replaying(uncertain):
    reducer = IntentReducer()
    a, b = cast(1), cast(2)
    reducer.propose(a)
    assert reducer.dispatched(a)
    if uncertain:
        assert reducer.settled(a, outcome=ci.UNCERTAIN)
    assert not reducer.jump(a)  # nothing newer is waiting
    reducer.propose(b)
    assert not reducer.dispatched(b) and not reducer.jump(b)
    assert reducer.jump(a) and not reducer.jump(a)
    assert reducer.dispatched(b)
    assert not reducer.settled(a, outcome=ci.FAILED)
    assert not reducer.reconcile(a, outcome=ci.CONFIRMED)
    assert reducer.dispatched_for("room", "tv") == b
    assert reducer.propose(a).action == ci.STALE


def test_jump_lets_stop_past_a_stuck_cast_but_never_jumps_a_control():
    reducer = IntentReducer()
    a = cast(1)
    reducer.propose(a)
    reducer.dispatched(a)
    stop = Intent("room", ci.STOP, "stop", "tv", "s1", 0, 2)
    reducer.propose(stop)
    assert reducer.jump(a) and reducer.dispatched(stop)
    reducer.propose(cast(3))
    assert not reducer.jump(stop)


def test_recast_replaces_at_once_and_keeps_the_waiting_casts_deadline(policy, clock):
    start(policy.admit(cast(1)))
    policy.admit(cast(2))
    clock.now += ct.STUCK_AFTER - 1
    again = start(policy.recast(cast(3))).cast
    assert again.intent == cast(3) and view(policy).waiting == cast(2)
    assert view(policy).takeover_in == 1 and view(policy).cooldown_in == 0


def test_recast_of_a_playing_cast_restarts_the_stuck_clock(policy, clock):
    policy.confirmed(start(policy.admit(cast(1))).cast)
    clock.now += ct.STUCK_AFTER
    policy.recast(cast(2))
    policy.admit(cast(3))
    assert view(policy).takeover_in == ct.STUCK_AFTER


def test_release_forgets_current_and_waiting_but_keeps_the_primed_cast(policy, clock):
    jumped(policy, clock)
    policy.admit(cast(3))
    policy.release("room", "tv")
    assert view(policy).current is None and view(policy).waiting is None
    assert view(policy).primed == cast(1)


def test_discarding_the_primed_cast_leaves_the_others(policy, clock):
    _a, b = jumped(policy, clock)
    assert kinds(policy.discard_primed("room", "tv")) == [DISCARD]
    assert view(policy).primed is None and view(policy).current == b


def test_after_release_a_later_failure_only_offers_the_primed_cast(policy, clock):
    a, _ = jumped(policy, clock)
    policy.release("room", "tv")
    clock.now += ct.COOLDOWN
    later = start(policy.admit(cast(3))).cast
    policy.failed(later)
    assert view(policy).current is None and view(policy).primed == a.intent
