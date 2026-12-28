"""Boundary and ordering guards for the pure mesh cast planner and energy scoring (#428).

Found by a single-mutant sweep: these literal boundaries and orderings were not asserted.
"""
from __future__ import annotations

import dataclasses
from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import energy_aware
from mesh_visibility import Seen, TargetEntry
from mesh_cast_planner import Capacity, NoRoute, Plan, Request, select


class Matrix:
    def __init__(self, *seen):
        self.target = TargetEntry("tv", "TV", ("cast",), (), ("h264",), tuple(seen), seen[0].state)

    def get(self, target_id):
        return self.target if target_id == "tv" else None


def _req(**kw):
    base = dict(target_id="tv", source_node_id="a", source_kind="seekable_media",
                codec="h264", current_session="s1", room_id="room")
    base.update(kw)
    return Request(**base)


def _cap(node, *, direct=("h264",), remux=(), **kw):
    return replace(Capacity(node, 0, frozenset(direct), frozenset(remux), frozenset(), 1, True, True, True, 2), **kw)


def _ready(*ids):
    return Matrix(*(Seen(n, "ready", 0) for n in ids))


def test_a_proxied_direct_read_beats_a_remux_even_when_remux_is_closer():
    nodes = (_cap("b", rtt_ms=500), _cap("c", direct=(), remux=("h264",), rtt_ms=1))
    plan = select(_req(), _ready("b", "c"), nodes)
    assert (plan.processing_node_id, plan.mode) == ("b", "range_proxy")


def test_remux_beats_transcode_even_when_transcode_is_closer():
    nodes = (_cap("b", direct=(), remux=("h264",), rtt_ms=500),
             replace(_cap("c", direct=()), codecs_transcode=frozenset({"h264"}), rtt_ms=1))
    plan = select(_req(), _ready("b", "c"), nodes)
    assert (plan.processing_node_id, plan.mode) == ("b", "remux")


def test_rtt_boundary_is_two_to_the_thirty_first():
    ok = select(_req(), _ready("b"), (_cap("b", rtt_ms=2**31),))
    assert isinstance(ok, Plan)
    assert select(_req(), _ready("b"), (_cap("b", rtt_ms=2**31 + 1),)).code == "invalid_request"


def test_codec_set_boundary_is_sixty_four():
    sixty_four = tuple(f"c{i}" for i in range(64))
    assert isinstance(select(_req(codec="c0"), _ready("b"), (_cap("b", direct=sixty_four),)), Plan)
    sixty_five = tuple(f"c{i}" for i in range(65))
    assert select(_req(codec="c0"), _ready("b"), (_cap("b", direct=sixty_five),)).code == "invalid_request"


def test_single_character_codec_names_are_accepted():
    assert isinstance(select(_req(codec="a"), _ready("b"), (_cap("b", direct=("a",)),)), Plan)


@pytest.mark.parametrize("value", [
    _req(), _cap("b"), Plan("b", "tv", "direct", "a", "s1"), NoRoute("target_missing", "m")])
def test_planner_values_are_immutable(value):
    field = dataclasses.fields(value)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(value, field, getattr(value, field))


def test_a_missing_latency_counts_as_zero_in_energy_ties():
    best = energy_aware.choose([{"id": "a", "latency_ms": 0.5}, {"id": "b"}])
    assert best["id"] == "b"
