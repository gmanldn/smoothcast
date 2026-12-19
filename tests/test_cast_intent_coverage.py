"""Edge and boundary coverage for the cast intent reducer (#1242)."""
from __future__ import annotations

import pytest

import cast_intent as ci
from cast_intent import Decision, Intent, IntentReducer


def mk(kind, *, seq=1, term=0, session="s1", target="tv", room="r", command=None):
    return Intent(room, kind, command or f"c{seq}", target, session, term, seq)


@pytest.mark.parametrize("cap", [0, -1, ci.MAX_TARGETS + 1, True, 1.5, "3"])
def test_invalid_capacity_rejected(cap):
    with pytest.raises(ValueError):
        IntentReducer(max_targets=cap)


def test_queue_intents_are_independent_and_untracked():
    r = IntentReducer()
    d = r.propose(Intent("r", ci.QUEUE, "q1"))
    assert d == Decision(ci.INDEPENDENT, Intent("r", ci.QUEUE, "q1"))
    assert r.pending_for("r", "") is None


@pytest.mark.parametrize("intent", [
    Intent("r", "bogus", "c", "tv"),
    Intent("r", ci.CAST_NOW, "c", ""),
    Intent("r", ci.CAST_NOW, "c", "tv", term=-1),
    Intent("r", ci.CAST_NOW, "c", "tv", sequence=-1),
    Intent("r", ci.CAST_NOW, "c", "tv", term=True),
    Intent("r", ci.CAST_NOW, "c", "tv", sequence=1.0),
])
def test_malformed_intents_raise(intent):
    with pytest.raises(ValueError):
        IntentReducer().propose(intent)


def test_capacity_exhaustion_and_stale_boundary():
    r = IntentReducer(max_targets=1)
    assert r.propose(mk(ci.CAST_NOW, seq=1)).action == ci.DISPATCH
    assert r.propose(mk(ci.CAST_NOW, target="other")).action == ci.CAPACITY
    # equal position is stale; a higher term resets sequence ordering
    assert r.propose(mk(ci.CAST_NOW, seq=1)).action == ci.STALE
    assert r.propose(mk(ci.CAST_NOW, seq=0, term=1, session="s2")).action == ci.SUPERSEDE


def test_seek_and_volume_coalesce_only_same_kind_and_session():
    r = IntentReducer()
    cast = mk(ci.CAST_NOW, seq=1)
    r.propose(cast)
    r.dispatched(cast)
    assert r.propose(mk(ci.SEEK, seq=2)).action == ci.DISPATCH
    d = r.propose(mk(ci.SEEK, seq=3))
    assert d.action == ci.COALESCE and d.superseded.sequence == 2
    d = r.propose(mk(ci.VOLUME, seq=4))
    assert d.action == ci.SUPERSEDE and d.superseded.kind == ci.SEEK


@pytest.mark.parametrize("control", [
    dict(session="old"), dict(term=1)])
def test_control_from_other_session_or_term_is_blocked(control):
    r = IntentReducer()
    r.propose(mk(ci.CAST_NOW, seq=1))
    d = r.propose(mk(ci.SEEK, seq=2, **control))
    assert d.action == ci.BLOCKED
    assert r.pending_for("r", "tv").kind == ci.CAST_NOW


def test_control_blocked_after_stop_and_while_cast_is_pending():
    r = IntentReducer()
    r.propose(mk(ci.CAST_NOW, seq=1))
    assert r.propose(mk(ci.VOLUME, seq=2)).action == ci.BLOCKED  # lifecycle still pending
    r.propose(mk(ci.STOP, seq=3))
    assert r.propose(mk(ci.SEEK, seq=4)).action == ci.BLOCKED


def test_dispatched_requires_exact_pending_and_single_flight():
    r = IntentReducer()
    a, b = mk(ci.CAST_NOW, seq=1), mk(ci.CAST_NOW, seq=2)
    assert not r.dispatched(a)  # unknown target
    r.propose(a)
    r.propose(b)
    assert not r.dispatched(a)  # superseded
    assert r.dispatched(b)
    assert not r.dispatched(b)  # no longer pending
    assert r.dispatched_for("r", "tv") == b
    assert r.dispatched_for("r", "nope") is None


def test_settled_validation_and_unknown_dispatch():
    r = IntentReducer()
    a = mk(ci.CAST_NOW)
    with pytest.raises(ValueError):
        r.settled(a, outcome="maybe")
    assert not r.settled(a)  # unknown target
    r.propose(a)
    assert not r.settled(a)  # pending, not dispatched
    r.dispatched(a)
    assert r.settled(a)
    assert r.dispatched_for("r", "tv") is None


def test_uncertain_fence_blocks_ordinary_settle_until_reconciled():
    r = IntentReducer()
    a = mk(ci.CAST_NOW)
    r.propose(a)
    r.dispatched(a)
    assert r.settled(a, outcome=ci.UNCERTAIN)
    assert r.uncertain_for("r", "tv") == a
    assert not r.settled(a)  # late callback cannot clear
    assert not r.dispatched(mk(ci.CAST_NOW, seq=2))
    with pytest.raises(ValueError):
        r.reconcile(a, outcome=ci.UNCERTAIN)
    assert not r.reconcile(mk(ci.CAST_NOW, seq=9), outcome=ci.CONFIRMED)
    assert r.reconcile(a, outcome=ci.CONFIRMED)
    assert r.uncertain_for("r", "tv") is None
    assert not r.reconcile(a, outcome=ci.CONFIRMED)  # not uncertain any more
    assert r.uncertain_for("r", "missing") is None


def test_failed_cast_drops_queued_controls_and_blocks_later_ones():
    r = IntentReducer()
    cast = mk(ci.CAST_NOW, seq=1)
    r.propose(cast)
    r.dispatched(cast)
    r.propose(mk(ci.SEEK, seq=2))
    assert r.settled(cast, outcome=ci.FAILED)
    assert r.pending_for("r", "tv") is None
    assert r.propose(mk(ci.VOLUME, seq=3)).action == ci.BLOCKED
    # a fresh cast re-establishes the lifecycle
    assert r.propose(mk(ci.CAST_NOW, seq=4)).action == ci.DISPATCH


def test_failed_control_does_not_touch_lifecycle():
    r = IntentReducer()
    cast = mk(ci.CAST_NOW, seq=1)
    r.propose(cast)
    r.dispatched(cast)
    r.settled(cast)
    seek = mk(ci.SEEK, seq=2)
    r.propose(seek)
    r.dispatched(seek)
    r.settled(seek, outcome=ci.FAILED)
    assert r.propose(mk(ci.SEEK, seq=3)).action == ci.DISPATCH


def test_preparation_currency_and_cancellation():
    r = IntentReducer()
    a, b = mk(ci.CAST_NOW, seq=1), mk(ci.CAST_NOW, seq=2)
    assert not r.preparation_is_current(a)
    assert not r.cancel_preparation(a)
    r.propose(a)
    assert r.preparation_is_current(a)
    r.propose(b)
    assert not r.preparation_is_current(a)
    assert not r.cancel_preparation(a)
    assert r.cancel_preparation(b)
    assert not r.cancel_preparation(b)
    # cancelled lifecycle fails closed; replay fence retained
    assert r.propose(mk(ci.SEEK, seq=3)).action == ci.BLOCKED
    assert r.propose(b).action == ci.STALE


def test_targets_and_rooms_are_isolated():
    r = IntentReducer()
    r.propose(mk(ci.CAST_NOW, target="a"))
    assert r.propose(mk(ci.CAST_NOW, target="b")).action == ci.DISPATCH
    assert r.propose(mk(ci.CAST_NOW, target="a", room="r2")).action == ci.DISPATCH


def test_cancelling_a_pending_control_leaves_lifecycle_intact():
    r = IntentReducer()
    cast = mk(ci.CAST_NOW, seq=1)
    r.propose(cast)
    r.dispatched(cast)
    r.settled(cast)
    seek = mk(ci.SEEK, seq=2)
    r.propose(seek)
    assert r.cancel_preparation(seek)
    assert r.propose(mk(ci.SEEK, seq=3)).action == ci.DISPATCH  # session still live
