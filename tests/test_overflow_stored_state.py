"""Huge or infinite JSON numbers in peer or stored state must degrade, not raise OverflowError."""
from __future__ import annotations

import json

import pytest

import lyrics_sync
import rooms_zones
import sc_core
import series_model
import skip_segments

HOSTILE = ["1" + "0" * 400, "-1" + "0" * 400, "1e999"]


def _tomb_merge(raw, tmp_path):
    rooms_zones.Rooms().merge({"tombstones": {"r": json.loads(raw)}})


def _room_merge(raw, tmp_path):
    rooms_zones.Rooms().merge({"rooms": [{"id": "r", "updated_at": json.loads(raw)}]})


def _rooms_load(raw, tmp_path):
    p = tmp_path / "rooms.json"
    p.write_text('{"version": %d, "rooms": [], "tombstones": {"k": %s}}' % (rooms_zones.VERSION, raw))
    rooms_zones.Rooms(p)


def _offsets_load(raw, tmp_path):
    p = tmp_path / "offsets.json"
    p.write_text('{"k": %s}' % raw)
    lyrics_sync.Offsets(p)


CASES = {
    "rooms_zones.merge-tombstone": _tomb_merge,
    "rooms_zones.merge-updated_at": _room_merge,
    "rooms_zones.load": _rooms_load,
    "lyrics_sync.Offsets": _offsets_load,
    "sc_core._count": lambda raw, tp: sc_core._count(json.loads(raw)),
    "series_model.parse": lambda raw, tp: series_model.parse("x", {"show": "a", "season": json.loads(raw), "episode": 1}),
    "skip_segments.from_chapters": lambda raw, tp: skip_segments.from_chapters(
        [{"start": json.loads(raw), "end": json.loads(raw)}]),
}


@pytest.mark.parametrize("raw", HOSTILE)
@pytest.mark.parametrize("name", sorted(CASES))
def test_huge_or_infinite_numbers_degrade(name, raw, tmp_path):
    try:
        CASES[name](raw, tmp_path)
    except OverflowError:
        pytest.fail(f"{name} raised OverflowError for {raw[:6]}")
