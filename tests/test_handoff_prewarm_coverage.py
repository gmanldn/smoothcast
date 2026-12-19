"""Boundary and staleness coverage for handoff_prewarm (pure, no clocks)."""
import pytest

import handoff_prewarm as hp
from handoff_prewarm import Prewarm


@pytest.mark.parametrize("duration,position,expected", [
    (100, 100 - hp.MIN_REMAINING_S, True),            # exactly at the near edge
    (100, 100 - hp.MIN_REMAINING_S + 0.1, False),     # just too close
    (100, 100 - hp.LEAD_S, True),                     # exactly at the far edge
    (100, 100 - hp.LEAD_S - 0.1, False),              # just too early
    (100, 120, False),                                # position past the end
    (True, 50, False),                                # bool is not a number
    (100, False, False),
    ("100", 50, False),
    (None, 50, False),
    (float("inf"), 50, False),
    (100, float("-inf"), False),
    (100, float("nan"), False),
])
def test_should_start_boundaries(duration, position, expected):
    assert Prewarm().should_start(duration, position, "next") is expected


@pytest.mark.parametrize("item", [None, ""])
def test_should_start_requires_next_item(item):
    assert not Prewarm().should_start(100, 70, item)


def test_other_item_in_flight_does_not_block_new_item():
    p = Prewarm()
    p.begin("b", 0)
    assert p.should_start(100, 70, "c")
    assert not p.should_start(100, 70, "b")


def test_begin_supersedes_ready_result_and_tokens_increase():
    p = Prewarm()
    t1 = p.begin("b", 0)
    assert p.finish(t1, "probe")
    t2 = p.begin("c", 1)
    assert t2 > t1
    assert p.take("b", 2) is None      # ready result dropped by begin
    assert not p.finish(t1, "late")


def test_finish_without_active_or_twice_is_rejected():
    p = Prewarm()
    assert not p.finish(1, "x")
    t = p.begin("b", 0)
    assert p.finish(t, "x")
    assert not p.finish(t, "again")


def test_take_age_boundary_and_wrong_item_consumes():
    p = Prewarm()
    p.finish(p.begin("b", 10.0), "ok")
    assert p.take("b", 10.0 + hp.MAX_AGE_S) == "ok"       # inclusive limit
    p.finish(p.begin("b", 10.0), "old")
    assert p.take("b", 10.0 + hp.MAX_AGE_S + 0.01) is None
    p.finish(p.begin("b", 0), "x")
    assert p.take("other", 1) is None
    assert p.take("b", 1) is None                         # wrong-item take consumed it


def test_cancel_invalidates_in_flight_token():
    p = Prewarm()
    t = p.begin("b", 0)
    p.cancel()
    assert not p.finish(t, "x")
    assert p.should_start(100, 70, "b")
