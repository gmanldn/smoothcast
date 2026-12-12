"""Edge pins for the cast intent reducer: strict integer fields, capacity bounds, the
same-session-different-term control fence, and the uncertain/dispatched accessors."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_intent as ci  # noqa: E402


def _intent(kind=ci.CAST_NOW, *, term=1, sequence=1, session="s", cmd="c"):
    return ci.Intent("room", kind, cmd, "tv", session, term, sequence)


def test_term_and_sequence_must_be_real_non_negative_ints():
    for field in ("term", "sequence"):
        for bad in (True, 1.0, -1, "1", None):
            kwargs = {"term": 1, "sequence": 1, field: bad}
            with pytest.raises(ValueError):
                ci.IntentReducer().propose(_intent(**kwargs))


def test_zero_term_and_sequence_are_valid():
    got = ci.IntentReducer().propose(_intent(term=0, sequence=0))
    assert got.action == ci.DISPATCH


def test_capacity_must_be_an_int_between_one_and_the_ceiling():
    assert ci.MAX_TARGETS == 1024
    for bad in (0, -1, 1025, True, 1.0, "5", None):
        with pytest.raises(ValueError):
            ci.IntentReducer(max_targets=bad)
    ci.IntentReducer(max_targets=1)
    ci.IntentReducer(max_targets=1024)


def test_a_control_in_a_newer_term_is_blocked_even_for_the_same_session():
    reducer = ci.IntentReducer()
    cast = _intent(term=1, sequence=1)
    reducer.propose(cast)
    assert reducer.dispatched(cast)          # a control is blocked while its cast is still pending
    same_term = reducer.propose(_intent(ci.SEEK, term=1, sequence=2))
    assert same_term.action == ci.DISPATCH
    newer_term = reducer.propose(_intent(ci.SEEK, term=2, sequence=3))
    assert newer_term.action == ci.BLOCKED


def test_uncertain_for_reports_only_an_uncertain_dispatch():
    reducer = ci.IntentReducer()
    cast = _intent()
    reducer.propose(cast)
    assert reducer.uncertain_for("room", "tv") is None
    assert reducer.dispatched(cast)
    assert reducer.dispatched_for("room", "tv") == cast
    assert reducer.uncertain_for("room", "tv") is None        # dispatched, not uncertain
    assert reducer.settled(cast, outcome=ci.UNCERTAIN)
    assert reducer.uncertain_for("room", "tv") == cast
    assert reducer.uncertain_for("room", "other") is None
    assert reducer.dispatched_for("room", "other") is None
    assert reducer.pending_for("room", "other") is None


def test_pending_and_dispatched_accessors_are_distinct():
    reducer = ci.IntentReducer()
    cast = _intent()
    reducer.propose(cast)
    assert reducer.pending_for("room", "tv") == cast
    assert reducer.dispatched_for("room", "tv") is None
    reducer.dispatched(cast)
    assert reducer.pending_for("room", "tv") is None
    assert reducer.dispatched_for("room", "tv") == cast
