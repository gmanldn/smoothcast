"""Pure latest-intent-wins reducer: supersession, coalescing and isolation (#1242)."""
from __future__ import annotations

import pytest

import cast_intent
from cast_intent import Intent, IntentReducer


def _intent(kind, *, target="tv", session="s1", sequence=1, command="c1", room="room", term=0):
    return Intent(room_id=room, kind=kind, command_id=command, target_id=target,
                  session_id=session, sequence=sequence, term=term)


def test_cast_now_supersedes_an_undispatched_preparation():
    reducer = IntentReducer()
    assert reducer.propose(_intent(cast_intent.CAST_NOW, sequence=1, command="c1")).action == cast_intent.DISPATCH
    second = reducer.propose(_intent(cast_intent.CAST_NOW, sequence=2, command="c2"))
    assert second.action == cast_intent.SUPERSEDE
    assert second.superseded is not None and second.superseded.command_id == "c1"
    assert reducer.pending_for("room", "tv").command_id == "c2"


def test_a_dispatched_cast_is_not_undone_by_a_later_intent():
    reducer = IntentReducer()
    first = _intent(cast_intent.CAST_NOW, sequence=1, command="c1")
    reducer.propose(first)
    reducer.dispatched(first)
    later = reducer.propose(_intent(cast_intent.CAST_NOW, sequence=2, command="c2"))
    assert later.action == cast_intent.DISPATCH
    assert reducer.dispatched_for("room", "tv").command_id == "c1"
    assert reducer.pending_for("room", "tv").command_id == "c2"


def test_stop_invalidates_a_pending_preparation():
    reducer = IntentReducer()
    reducer.propose(_intent(cast_intent.CAST_NOW, sequence=1, command="c1"))
    stop = reducer.propose(_intent(cast_intent.STOP, sequence=2, command="c2"))
    assert stop.action == cast_intent.SUPERSEDE
    assert stop.superseded is not None and stop.superseded.command_id == "c1"


def test_seek_coalesces_only_within_the_same_session():
    reducer = IntentReducer()
    reducer.propose(_intent(cast_intent.SEEK, session="s1", sequence=1, command="c1"))
    assert reducer.propose(_intent(cast_intent.SEEK, session="s1", sequence=2, command="c2")).action == cast_intent.COALESCE
    assert reducer.propose(_intent(cast_intent.SEEK, session="s2", sequence=3, command="c3")).action == cast_intent.SUPERSEDE


def test_volume_coalesces_within_the_same_session():
    reducer = IntentReducer()
    reducer.propose(_intent(cast_intent.VOLUME, sequence=1, command="c1"))
    assert reducer.propose(_intent(cast_intent.VOLUME, sequence=2, command="c2")).action == cast_intent.COALESCE


def test_a_different_kind_supersedes_rather_than_coalesces():
    reducer = IntentReducer()
    reducer.propose(_intent(cast_intent.SEEK, sequence=1, command="c1"))
    assert reducer.propose(_intent(cast_intent.VOLUME, sequence=2, command="c2")).action == cast_intent.SUPERSEDE


def test_stale_sequences_are_ignored():
    reducer = IntentReducer()
    reducer.propose(_intent(cast_intent.CAST_NOW, sequence=5, command="c5"))
    assert reducer.propose(_intent(cast_intent.CAST_NOW, sequence=5, command="c5b")).action == cast_intent.STALE
    assert reducer.propose(_intent(cast_intent.CAST_NOW, sequence=4, command="c4")).action == cast_intent.STALE


def test_queue_edits_are_independent():
    reducer = IntentReducer()
    assert reducer.propose(_intent(cast_intent.QUEUE, target="", sequence=1, command="q1")).action == cast_intent.INDEPENDENT
    assert reducer.propose(_intent(cast_intent.QUEUE, target="", sequence=2, command="q2")).action == cast_intent.INDEPENDENT


def test_targets_are_isolated():
    reducer = IntentReducer()
    assert reducer.propose(_intent(cast_intent.CAST_NOW, target="tv-a", sequence=1, command="a1")).action == cast_intent.DISPATCH
    assert reducer.propose(_intent(cast_intent.CAST_NOW, target="tv-b", sequence=1, command="b1")).action == cast_intent.DISPATCH
    assert reducer.pending_for("room", "tv-a").command_id == "a1"
    assert reducer.pending_for("room", "tv-b").command_id == "b1"


def test_settled_clears_the_dispatched_intent():
    reducer = IntentReducer()
    intent = _intent(cast_intent.CAST_NOW, sequence=1, command="c1")
    reducer.propose(intent)
    reducer.dispatched(intent)
    reducer.settled(intent)
    assert reducer.dispatched_for("room", "tv") is None


def test_unknown_kind_and_missing_target_are_rejected():
    reducer = IntentReducer()
    with pytest.raises(ValueError):
        reducer.propose(_intent("teleport", sequence=1))
    with pytest.raises(ValueError):
        reducer.propose(_intent(cast_intent.CAST_NOW, target="", sequence=1))


def test_settlement_does_not_reset_intent_watermark():
    reducer = IntentReducer()
    intent = _intent(cast_intent.CAST_NOW, sequence=5)
    reducer.propose(intent)
    assert reducer.dispatched(intent)
    reducer.settled(intent)
    assert reducer.propose(intent).action == cast_intent.STALE
    assert reducer.propose(_intent(cast_intent.STOP, sequence=4)).action == cast_intent.STALE
    assert reducer.pending_for("room", "tv") is None


def test_superseded_preparation_cannot_claim_dispatch():
    reducer = IntentReducer()
    first = _intent(cast_intent.CAST_NOW, sequence=1, command="a")
    stop = _intent(cast_intent.STOP, sequence=2, command="b")
    reducer.propose(first)
    reducer.propose(stop)
    assert not reducer.dispatched(first)
    assert reducer.pending_for("room", "tv") == stop
    assert reducer.dispatched_for("room", "tv") is None
    assert reducer.dispatched(stop)


def test_inflight_action_cannot_be_overwritten_or_settled_by_stale_callback():
    reducer = IntentReducer()
    first = _intent(cast_intent.CAST_NOW, sequence=1, command="same")
    second = _intent(cast_intent.CAST_NOW, sequence=2, command="same")
    reducer.propose(first)
    assert reducer.dispatched(first)
    reducer.propose(second)
    assert not reducer.dispatched(second)
    reducer.settled(second)
    assert reducer.dispatched_for("room", "tv") == first
    reducer.settled(first)
    assert reducer.dispatched(second)
    reducer.settled(first)
    assert reducer.dispatched_for("room", "tv") == second


def test_new_term_accepts_reset_sequence_and_rejects_old_term():
    reducer = IntentReducer()
    old = _intent(cast_intent.SEEK, term=1, sequence=99)
    new = _intent(cast_intent.SEEK, term=2, sequence=1)
    reducer.propose(old)
    assert reducer.propose(new).action == cast_intent.SUPERSEDE
    assert reducer.propose(_intent(cast_intent.STOP, term=1, sequence=100)).action == cast_intent.STALE
    assert not reducer.dispatched(old)
    assert reducer.dispatched(new)


@pytest.mark.parametrize("field,value", [("term", True), ("sequence", -1), ("term", 1.5)])
def test_invalid_intent_counters_rejected(field, value):
    from dataclasses import replace

    reducer = IntentReducer()
    intent = replace(_intent(cast_intent.CAST_NOW), **{field: value})
    with pytest.raises(ValueError):
        reducer.propose(intent)


def test_seek_cannot_supersede_pending_cast_now():
    reducer = IntentReducer()
    cast = _intent(cast_intent.CAST_NOW, session="new", sequence=1)
    reducer.propose(cast)
    assert reducer.propose(_intent(cast_intent.SEEK, session="new", sequence=2)).action == cast_intent.BLOCKED
    assert reducer.pending_for("room", "tv") == cast
    assert reducer.dispatched(cast)


def test_old_session_control_cannot_disturb_replacement():
    reducer = IntentReducer()
    cast = _intent(cast_intent.CAST_NOW, session="new", sequence=1)
    reducer.propose(cast)
    assert reducer.dispatched(cast)
    reducer.settled(cast)
    assert reducer.propose(_intent(cast_intent.VOLUME, session="old", sequence=2)).action == cast_intent.BLOCKED
    assert reducer.propose(_intent(cast_intent.SEEK, session="new", sequence=3)).action == cast_intent.DISPATCH


def test_stop_remains_authoritative_until_explicit_new_cast():
    reducer = IntentReducer()
    stop = _intent(cast_intent.STOP, sequence=1)
    reducer.propose(stop)
    assert reducer.propose(_intent(cast_intent.VOLUME, sequence=2)).action == cast_intent.BLOCKED
    assert reducer.dispatched(stop)
    reducer.settled(stop)
    assert reducer.propose(_intent(cast_intent.SEEK, sequence=3)).action == cast_intent.BLOCKED
    cast = _intent(cast_intent.CAST_NOW, session="next", sequence=4)
    assert reducer.propose(cast).action == cast_intent.DISPATCH
    assert reducer.dispatched(cast)
    reducer.settled(cast)
    assert reducer.propose(_intent(cast_intent.VOLUME, session="next", sequence=5)).action == cast_intent.DISPATCH


def test_only_one_worker_claims_same_pending_intent():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    reducer = IntentReducer()
    intent = _intent(cast_intent.CAST_NOW)
    reducer.propose(intent)
    barrier = Barrier(8)

    def claim(_):
        barrier.wait(timeout=5)
        return reducer.dispatched(intent)

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(claim, range(8))) == 1
    assert reducer.dispatched_for("room", "tv") == intent


def test_preparation_fence_rejects_superseded_and_dispatched_work():
    reducer = IntentReducer()
    a = _intent(cast_intent.CAST_NOW, sequence=1, command="a")
    b = _intent(cast_intent.CAST_NOW, sequence=2, command="b")
    other = _intent(cast_intent.CAST_NOW, target="other")
    assert not reducer.preparation_is_current(a)
    reducer.propose(a)
    reducer.propose(other)
    assert reducer.preparation_is_current(a)
    reducer.propose(b)
    assert not reducer.preparation_is_current(a)
    assert reducer.preparation_is_current(b)
    assert reducer.preparation_is_current(other)
    assert reducer.dispatched(b)
    assert not reducer.preparation_is_current(b)


def test_concurrent_proposals_retain_highest_sequence():
    from concurrent.futures import ThreadPoolExecutor

    reducer = IntentReducer()
    intents = [_intent(cast_intent.CAST_NOW, sequence=i, command=str(i))
               for i in range(1, 101)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(reducer.propose, reversed(intents)))
    assert reducer.pending_for("room", "tv") == intents[-1]


def test_target_capacity_retains_replay_fences_and_existing_target_access():
    reducer = IntentReducer(max_targets=1)
    first = _intent(cast_intent.CAST_NOW)
    reducer.propose(first)
    assert reducer.dispatched(first)
    reducer.settled(first)
    assert reducer.propose(_intent(cast_intent.CAST_NOW, target="other")).action == cast_intent.CAPACITY
    assert reducer.propose(first).action == cast_intent.STALE
    assert reducer.propose(_intent(cast_intent.STOP, sequence=2)).action == cast_intent.DISPATCH


def test_cancel_preparation_preserves_watermark_and_blocks_stale_controls():
    reducer = IntentReducer()
    first = _intent(cast_intent.CAST_NOW, sequence=1)
    second = _intent(cast_intent.CAST_NOW, sequence=2)
    reducer.propose(first)
    reducer.propose(second)
    assert not reducer.cancel_preparation(first)
    assert reducer.cancel_preparation(second)
    assert not reducer.dispatched(second)
    assert reducer.propose(second).action == cast_intent.STALE
    assert reducer.propose(_intent(cast_intent.SEEK, sequence=3)).action == cast_intent.BLOCKED
    third = _intent(cast_intent.CAST_NOW, sequence=4)
    assert reducer.propose(third).action == cast_intent.DISPATCH
    assert reducer.dispatched(third)
    assert not reducer.cancel_preparation(third)


@pytest.mark.parametrize("capacity", [0, -1, True, 1025])
def test_invalid_target_capacity(capacity):
    with pytest.raises(ValueError):
        IntentReducer(max_targets=capacity)


def test_uncertain_cast_fences_new_term_and_late_callbacks_but_not_other_targets():
    reducer = IntentReducer()
    first = _intent(cast_intent.CAST_NOW, term=1, sequence=1)
    second = _intent(cast_intent.CAST_NOW, term=2, sequence=1, command="new")
    other = _intent(cast_intent.CAST_NOW, target="other")
    reducer.propose(first)
    assert reducer.dispatched(first)
    assert reducer.settled(first, outcome=cast_intent.UNCERTAIN)
    reducer.propose(second)
    assert reducer.uncertain_for("room", "tv") == first
    assert not reducer.settled(first)
    assert not reducer.settled(first, outcome=cast_intent.UNCERTAIN)
    assert not reducer.reconcile(second, outcome=cast_intent.CONFIRMED)
    assert not reducer.dispatched(second)
    reducer.propose(other)
    assert reducer.dispatched(other)
    assert reducer.propose(_intent(cast_intent.QUEUE)).action == cast_intent.INDEPENDENT
    assert reducer.reconcile(first, outcome=cast_intent.CONFIRMED)
    assert not reducer.reconcile(first, outcome=cast_intent.CONFIRMED)
    assert reducer.uncertain_for("room", "tv") is None
    assert reducer.dispatched(second)
    assert not reducer.settled(first)
    assert reducer.dispatched_for("room", "tv") == second


@pytest.mark.parametrize("ambiguous", [False, True])
def test_failed_cast_drops_waiting_controls_and_retains_watermark(ambiguous):
    reducer = IntentReducer()
    cast = _intent(cast_intent.CAST_NOW)
    seek = _intent(cast_intent.SEEK, sequence=2, command="seek")
    reducer.propose(cast)
    assert reducer.dispatched(cast)
    reducer.propose(seek)
    if ambiguous:
        assert reducer.settled(cast, outcome=cast_intent.UNCERTAIN)
        assert reducer.reconcile(cast, outcome=cast_intent.FAILED)
    else:
        assert reducer.settled(cast, outcome=cast_intent.FAILED)
    assert reducer.pending_for("room", "tv") is None
    assert not reducer.dispatched(seek)
    assert reducer.propose(seek).action == cast_intent.STALE
    assert reducer.propose(_intent(cast_intent.VOLUME, sequence=3)).action == cast_intent.BLOCKED
    fresh = _intent(cast_intent.CAST_NOW, sequence=4)
    reducer.propose(fresh)
    assert reducer.dispatched(fresh)


def test_failed_old_cast_does_not_drop_newer_lifecycle_intent():
    reducer = IntentReducer()
    old = _intent(cast_intent.CAST_NOW)
    new = _intent(cast_intent.CAST_NOW, session="s2", sequence=2)
    reducer.propose(old)
    assert reducer.dispatched(old)
    assert reducer.settled(old, outcome=cast_intent.UNCERTAIN)
    reducer.propose(new)
    assert reducer.reconcile(old, outcome=cast_intent.FAILED)
    assert reducer.pending_for("room", "tv") == new
    assert reducer.dispatched(new)


def test_reconciliation_requires_uncertain_dispatch_and_terminal_outcome():
    reducer = IntentReducer()
    cast = _intent(cast_intent.CAST_NOW)
    reducer.propose(cast)
    assert reducer.dispatched(cast)
    assert not reducer.reconcile(cast, outcome=cast_intent.CONFIRMED)
    with pytest.raises(ValueError):
        reducer.settled(cast, outcome="timeout")
    assert reducer.settled(cast, outcome=cast_intent.UNCERTAIN)
    with pytest.raises(ValueError):
        reducer.reconcile(cast, outcome=cast_intent.UNCERTAIN)
    assert reducer.uncertain_for("room", "tv") == cast
