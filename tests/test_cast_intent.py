"""Pure latest-intent-wins reducer: supersession, coalescing and isolation (#1242)."""
from __future__ import annotations

import pytest

import cast_intent
from cast_intent import Intent, IntentReducer


def _intent(kind, *, target="tv", session="s1", sequence=1, command="c1", room="room"):
    return Intent(room_id=room, kind=kind, command_id=command, target_id=target,
                  session_id=session, sequence=sequence)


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
