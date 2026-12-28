"""Edge coverage for speaker_presets (#371): save validation, prune, recall planning."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import speaker_presets as sp

E = [{"room": "den", "volume": 40}, {"room": "loft", "volume": None}]


def test_save_validation_and_clamping():
    assert sp.save([], "  ", E, 0) == ([], None) and sp.save([], "Party", [], 0) == ([], None)
    out, pid = sp.save([], " " + "n" * 50, [{"room": 7, "volume": 150}, {"room": "b", "volume": -5}, {"room": "c", "volume": 12.9}], 5)
    assert out[0]["name"] == "n" * 30 and pid.startswith("pre") and out[0]["updated_at"] == 5 and out[0]["edited"] is False
    assert [e["volume"] for e in out[0]["entries"]] == [100, 0, 12] and out[0]["entries"][0]["room"] == "7"


def test_save_duplicate_names_cap_and_edit_in_place():
    base, pid = sp.save([], "Party", E, 1)
    assert sp.save(base, "PARTY", E, 2) == (base, None)                   # case-insensitive clash
    again, same = sp.save(base, "Party", [{"room": "x", "volume": 1}], 3, preset_id=pid)
    assert same == pid and len(again) == 1 and again[0]["entries"][0]["room"] == "x"
    full = [{"id": f"p{i}", "name": f"n{i}", "entries": E, "edited": False, "updated_at": 0} for i in range(sp.MAX_PRESETS)]
    assert sp.save(full, "new", E, 0) == (full, None)
    replaced, pid2 = sp.save(full, "renamed", E, 0, preset_id="p3")        # edits are allowed when full
    assert pid2 == "p3" and len(replaced) == sp.MAX_PRESETS


def test_prune_marks_edited_and_drops_empty():
    presets = [{"id": "a", "name": "A", "entries": E, "edited": False}, {"id": "b", "name": "B", "entries": E[:1], "edited": False},
               {"id": "c", "name": "C", "entries": E, "edited": True}, {"id": "d", "name": "D", "entries": E}]
    out = sp.prune(presets, {"den"})
    assert [(p["id"], p["edited"], len(p["entries"])) for p in out] == [("a", True, 1), ("b", False, 1), ("c", True, 1), ("d", True, 1)]
    assert [p["id"] for p in sp.prune(presets, {"loft"})] == ["a", "c", "d"]
    assert sp.prune(presets, set()) == []
    assert sp.prune(presets, {"den", "loft"})[0]["edited"] is False


def test_recall_guest_gate():
    preset = {"name": "P", "entries": E}
    r = sp.plan_recall(preset, {}, {}, guest=True)
    assert r["ok"] is False and "guests" in r["reason"]
    rooms = {"den": {"name": "Den", "receiver": "tv"}}
    assert sp.plan_recall(preset, rooms, {"tv": True}, guest=True, guests_allowed=True)["ok"] is True


def test_recall_group_ceilings_skips_and_toast():
    rooms = {"den": {"name": "Den", "receiver": "tv"}, "loft": {"name": "Loft", "receiver": "box"},
             "gym": {"name": "Gym"}, "bar": {"name": "Bar", "receiver": "spk"}}
    preset = {"name": "Party", "entries": [{"room": "den", "volume": 80}, {"room": "loft", "volume": None},
                                           {"room": "gym", "volume": 10}, {"room": "ghost", "volume": 10}, {"room": "bar", "volume": 20}]}
    r = sp.plan_recall(preset, rooms, {"tv": True, "box": False, "spk": True}, ceilings={"tv": 0.5, "spk": 0.9})
    assert r["ok"] and r["group"] == ["tv", "spk"] and r["volumes"] == {"tv": 0.5, "spk": 0.2}
    assert r["skipped"] == ["Loft", "Gym"]
    assert r["toast"] == "Party on · Loft skipped (speaker offline) · Gym skipped (speaker offline)"


def test_recall_none_available_and_no_ceiling_table():
    rooms = {"den": {"name": "Den", "receiver": "tv"}}
    preset = {"name": "P", "entries": [{"room": "den", "volume": 30}, {"room": "zzz", "volume": 5}]}
    r = sp.plan_recall(preset, rooms, {"tv": False})
    assert r["ok"] is False and r["skipped"] == ["Den"] and r["group"] == [] and "None of those rooms" in r["reason"]
    assert sp.plan_recall(preset, rooms, {"tv": True})["volumes"] == {"tv": 0.3}
