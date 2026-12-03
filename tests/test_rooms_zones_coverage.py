"""Extra branch coverage for named rooms (#370): validation, load fallbacks, merge edges."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import rooms_zones as rz


def room(rid="r1", name="A", receivers=(), updated_at=1.0, **kw):
    return {"id": rid, "name": name, "icon": "tv", "receivers": list(receivers),
            "default_video": None, "default_audio": None, "updated_at": updated_at, **kw}


def seeded(*rooms, tombstones=None):
    r = rz.Rooms()
    r.merge({"rooms": list(rooms), "tombstones": tombstones or {}})
    return r


def test_add_normalises_name_icon_and_ids():
    r = rz.Rooms()
    rid = r.add("  " + "x" * 50 + "  ", "nonsense", 7.0)
    assert rid.startswith("room") and len(rid) == 12
    assert r.rooms[rid]["name"] == "x" * rz.MAX_NAME
    assert r.rooms[rid]["icon"] == "tv"
    assert r.rooms[rid]["updated_at"] == 7.0 and r.rooms[rid]["receivers"] == []
    assert r.rooms[r.add("Den", "bed", 1)]["icon"] == "bed"


@pytest.mark.parametrize("name", ["", "   ", None])
def test_add_rejects_blank_names(name):
    r = rz.Rooms()
    assert r.add(name, "tv", 1) is None and r.rooms == {}


def test_add_rejects_case_insensitive_duplicates_and_enforces_cap():
    r = rz.Rooms()
    assert r.add("Lounge", "tv", 1)
    assert r.add("LOUNGE ", "tv", 1) is None
    for i in range(rz.MAX_ROOMS - 1):
        assert r.add(f"room {i}", "tv", 1)
    assert len(r.rooms) == rz.MAX_ROOMS
    assert r.add("one too many", "tv", 1) is None


def test_name_truncation_applies_before_duplicate_check():
    r = rz.Rooms()
    r.add("y" * rz.MAX_NAME, "tv", 1)
    assert r.add("y" * (rz.MAX_NAME + 5), "tv", 1) is None


def test_rename_rules():
    r = seeded(room("r1", "A"), room("r2", "B"))
    assert r.rename("r1", "a", 5) is True                     # own name, new case
    assert r.rooms["r1"]["name"] == "a" and r.rooms["r1"]["updated_at"] == 5
    assert r.rename("r1", "b", 6) is False                    # collides with r2
    assert r.rename("r1", "  ", 6) is False
    assert r.rename("r1", None, 6) is False
    assert r.rename("nope", "C", 6) is False
    assert r.rooms["r1"]["updated_at"] == 5
    assert r.rename("r2", "z" * 99, 8) and len(r.rooms["r2"]["name"]) == rz.MAX_NAME


def test_assign_rejects_unknown_room_and_blank_receiver():
    r = seeded(room("r1"))
    assert r.assign("nope", "tv", 2) is False
    assert r.assign("r1", "", 2) is False
    assert r.assign("r1", None, 2) is False
    assert r.rooms["r1"]["receivers"] == [] and r.rooms["r1"]["updated_at"] == 1.0


def test_assign_moves_receiver_clears_old_defaults_and_is_idempotent():
    r = seeded(room("r1", "A", ["tv"], default_video="tv", default_audio="tv"),
               room("r2", "B"))
    assert r.assign("r2", "tv", 9)
    assert r.rooms["r1"]["receivers"] == [] and r.rooms["r2"]["receivers"] == ["tv"]
    assert r.rooms["r1"]["default_video"] is None and r.rooms["r1"]["default_audio"] is None
    assert r.rooms["r1"]["updated_at"] == 9 and r.rooms["r2"]["updated_at"] == 9
    assert r.assign("r2", "tv", 10)
    assert r.rooms["r2"]["receivers"] == ["tv"]


def test_assign_keeps_other_defaults_in_old_room():
    r = seeded(room("r1", "A", ["tv", "bar"], default_video="tv", default_audio="bar"), room("r2", "B"))
    r.assign("r2", "tv", 3)
    assert r.rooms["r1"]["default_audio"] == "bar"
    assert r.rooms["r1"]["default_video"] is None


@pytest.mark.parametrize("rid,kind,recv,ok", [
    ("r1", "video", "tv", True), ("r1", "audio", "tv", True), ("r1", "video", None, True),
    ("r1", "video", "", True), ("r1", "video", "stranger", False), ("r1", "other", "tv", False),
    ("nope", "video", "tv", False),
])
def test_set_default(rid, kind, recv, ok):
    r = seeded(room("r1", receivers=["tv"], default_video="tv"))
    assert r.set_default(rid, kind, recv, 5) is ok
    if ok:
        assert r.rooms["r1"][f"default_{kind}"] == (recv or None) or recv == ""
        assert r.rooms["r1"]["updated_at"] == 5
    else:
        assert r.rooms["r1"]["updated_at"] == 1.0


def test_delete_records_tombstone_once():
    r = seeded(room("r1"))
    assert r.delete("nope", 3) is False and r.tombstones == {}
    assert r.delete("r1", 4) is True
    assert r.tombstones == {"r1": 4} and r.rooms == {}
    assert r.delete("r1", 5) is False
    assert r.state() == {"version": rz.VERSION, "rooms": [], "tombstones": {"r1": 4}}


def test_state_is_a_copy():
    r = seeded(room("r1"))
    s = r.state()
    s["tombstones"]["x"] = 1
    s["rooms"].clear()
    assert r.tombstones == {} and len(r.rooms) == 1


# -- persistence / load fallbacks (read-only, no fsync) -------------------------------

def _write(tmp_path, payload):
    p = tmp_path / "rooms.json"
    p.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return p


def test_load_valid_file_skips_non_dict_and_id_less_entries(tmp_path):
    p = _write(tmp_path, {"version": 1, "rooms": [room("r1"), "junk", {"name": "no id"}, 3, room("r2", "B")],
                          "tombstones": {"gone": 5, "str": "6.5"}})
    r = rz.Rooms(p)
    assert set(r.rooms) == {"r1", "r2"}
    assert r.tombstones == {"gone": 5.0, "str": 6.5}


@pytest.mark.parametrize("payload", [
    {"version": 1, "rooms": "nope", "tombstones": {}},
    {"version": 1, "rooms": [], "tombstones": []},
    {"version": 1, "rooms": [room("r1")], "tombstones": {"x": "bad"}},
    {"version": 1, "rooms": [room("r1")], "tombstones": {"x": None}},
])
def test_load_shape_errors_degrade_without_raising(tmp_path, payload):
    r = rz.Rooms(_write(tmp_path, payload))
    assert r.tombstones == {}
    if isinstance(payload["rooms"], list) and isinstance(payload["tombstones"], dict):
        assert "r1" in r.rooms


def test_load_missing_file_is_empty(tmp_path):
    r = rz.Rooms(tmp_path / "absent.json")
    assert r.rooms == {} and r.tombstones == {} and r.path == tmp_path / "absent.json"


def test_save_round_trip_through_a_path(tmp_path):
    p = tmp_path / "sub" / "rooms.json"
    p.parent.mkdir()
    r = rz.Rooms(p)
    rid = r.add("Den", "bed", 2)
    r.assign(rid, "tv", 3)
    r.delete(rid, 4)
    again = rz.Rooms(p)
    assert again.rooms == {} and again.tombstones == {rid: 4.0}


# -- merge edges -------------------------------------------------------------------

def test_merge_tombstone_equal_timestamp_deletes_and_older_does_not():
    r = seeded(room("r1", updated_at=5))
    assert r.merge({"tombstones": {"r1": 4}}) == 0 and "r1" in r.rooms
    assert r.tombstones["r1"] == 4                              # still recorded
    assert r.merge({"tombstones": {"r1": 5}}) == 1 and "r1" not in r.rooms
    assert r.tombstones["r1"] == 5


def test_merge_does_not_lower_an_existing_tombstone():
    r = seeded(tombstones={"r1": 10})
    r.merge({"tombstones": {"r1": 3}})
    assert r.tombstones["r1"] == 10


def test_merge_room_at_tombstone_time_is_blocked_newer_wins():
    r = seeded(tombstones={"r1": 10})
    assert r.merge({"rooms": [room("r1", updated_at=10)]}) == 0
    assert r.merge({"rooms": [room("r1", updated_at=10.5)]}) == 1


def test_merge_equal_timestamp_keeps_local():
    r = seeded(room("r1", "Local", updated_at=5))
    assert r.merge({"rooms": [room("r1", "Remote", updated_at=5)]}) == 0
    assert r.rooms["r1"]["name"] == "Local"


def test_merge_empty_and_none_fields_are_noops():
    r = seeded(room("r1"))
    assert r.merge({}) == 0
    assert r.merge({"rooms": None, "tombstones": None}) == 0
    assert len(r.rooms) == 1


@pytest.mark.parametrize("peer", [
    {"rooms": [{"id": "x"}]},                                   # missing updated_at
    {"rooms": [room("x", updated_at="soon")]},                  # unparsable timestamp
    {"rooms": [None]},
    {"tombstones": {"x": object()}},
    {"tombstones": [1, 2]},                                     # not a mapping
    {"rooms": 5},
])
def test_merge_malformed_peer_never_raises(peer):
    r = seeded(room("r1"))
    r.merge(peer)
    assert "r1" in r.rooms


def test_merge_keeps_changes_made_before_a_malformed_entry():
    r = rz.Rooms()
    n = r.merge({"rooms": [room("ok", updated_at=1), {"id": "bad"}]})
    assert n == 1 and "ok" in r.rooms


def test_merge_copies_receivers_and_handles_none():
    peer = room("r1", receivers=["tv"])
    r = seeded(peer)
    peer["receivers"].append("mutated")
    assert r.rooms["r1"]["receivers"] == ["tv"]
    r2 = rz.Rooms()
    r2.merge({"rooms": [{**room("r2"), "receivers": None}]})
    assert r2.rooms["r2"]["receivers"] == []


def test_merge_dedupes_receiver_to_the_newest_room():
    r = rz.Rooms()
    r.merge({"rooms": [room("old", "O", ["tv", "bar"], 1), room("new", "N", ["tv"], 2)]})
    assert r.rooms["new"]["receivers"] == ["tv"]
    assert r.rooms["old"]["receivers"] == ["bar"]


# -- views -------------------------------------------------------------------------

def test_picker_sorts_case_insensitively_and_reports_offline_and_missing():
    r = seeded(room("r1", "bedroom", ["tv", "ghost"], default_video="tv"),
               room("r2", "Attic", ["gone"]),
               room("r3", "Zoo", []))
    devs = [{"id": "tv", "name": "TV", "online": False}, {"id": "x", "name": "X", "online": True}]
    p = r.picker(devs)
    assert [x["name"] for x in p["rooms"]] == ["Attic", "bedroom", "Zoo"]
    attic, bed, zoo = p["rooms"]
    assert attic["subtitle"] == "No devices" and attic["online"] is False   # unknown receiver ids are hidden
    assert bed["subtitle"] == "TV · offline" and bed["video"] == "tv" and bed["audio"] is None
    assert zoo["subtitle"] == "No devices"
    assert p["other"] == [devs[1]]


def test_picker_online_if_any_device_online():
    r = seeded(room("r1", "A", ["a", "b"]))
    p = r.picker([{"id": "a", "name": "A", "online": False}, {"id": "b", "name": "B", "online": True}])
    assert p["rooms"][0]["online"] is True
    assert p["rooms"][0]["subtitle"] == "A + B · on"


def test_picker_with_no_rooms_or_receivers():
    assert rz.Rooms().picker([]) == {"rooms": [], "other": []}


def test_unassigned_filters_claimed_and_dismissed():
    r = seeded(room("r1", receivers=["a"]))
    devs = [{"id": i} for i in "abc"]
    assert [d["id"] for d in r.unassigned(devs, {"c"})] == ["b"]
    assert r.unassigned([], set()) == []
