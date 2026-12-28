"""Extra branch coverage for night mode filters, quiet hours, toggle plans and room levels (#390)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import night_mode as nm


@pytest.mark.parametrize("v,expected", [("off", "off"), ("light", "light"), ("strong", "strong"),
                                        ("LIGHT", "off"), ("", "off"), (None, "off"), (1, "off"), (["light"], "off")])
def test_clean_level(v, expected):
    assert nm.clean_level(v) == expected


def test_night_filter_off_and_unknown_are_empty():
    assert nm.night_filter("off") == "" and nm.night_filter("garbage") == "" and nm.night_filter(None) == ""


@pytest.mark.parametrize("level,thr,ratio,boost", [("light", -26, 2.5, 2), ("strong", -32, 5, 4)])
def test_night_filter_stereo_levels(level, thr, ratio, boost):
    f = nm.night_filter(level)
    comp, speech = f.split(",")
    assert comp.startswith(f"acompressor=threshold={thr}dB:ratio={ratio}:")
    assert speech == f"equalizer=f=3000:t=q:w=1.2:g={boost}"
    assert "pan=" not in f


@pytest.mark.parametrize("channels", [1, 2, 0, -3])
def test_night_filter_at_most_stereo_has_no_pan(channels):
    assert "pan=" not in nm.night_filter("light", channels)


@pytest.mark.parametrize("channels", [3, 6, 8])
def test_night_filter_multichannel_lifts_centre_only_and_is_bounded(channels):
    f = nm.night_filter("strong", channels)
    assert f.startswith("pan=5.1|FL=FL|FR=FR|FC=1.4*FC|LFE=0.6*LFE|BL=BL|BR=BR,acompressor=")
    assert len(f) <= 400 and "equalizer=" in f


def test_chain_order_is_fixed_and_skips_empty_stages():
    full = nm.chain("light", downmix="pan=stereo|FL=FL|FR=FR", eq="bass=g=3")
    parts = full.split(",")
    assert parts[0].startswith("pan=stereo") and parts[1].startswith("acompressor")
    assert parts[-1] == nm.LIMITER and "bass=g=3" in parts
    assert parts.index("bass=g=3") > parts.index(next(p for p in parts if p.startswith("equalizer")))
    assert nm.chain("off", limiter=False) == ""
    assert nm.chain("off") == nm.LIMITER
    assert nm.chain("off", eq="x", limiter=False) == "x"


def test_chain_downmix_forces_stereo_night_filter():
    out = nm.chain("light", channels=6, downmix="dm")
    assert "pan=5.1" not in out
    assert "pan=5.1" in nm.chain("light", channels=6)


@pytest.mark.parametrize("t,start,end,expected", [
    (0, 0, 0, False), (600, 600, 600, False),
    (600, 600, 700, True), (700, 600, 700, False), (599, 600, 700, False),
    (1320, 1320, 420, True), (1439, 1320, 420, True), (0, 1320, 420, True),
    (419, 1320, 420, True), (420, 1320, 420, False), (1319, 1320, 420, False), (720, 1320, 420, False),
])
def test_in_quiet_hours(t, start, end, expected):
    assert nm.in_quiet_hours(t, start, end) is expected


def test_toggle_no_change_needs_no_restart():
    assert nm.toggle("light", "light", 5, True, True) == {"restart": False}
    assert nm.toggle("bogus", "off", 5, True, True) == {"restart": False}      # both clean to "off"


def test_toggle_enabling_transcodes_audio_and_copies_video():
    plan = nm.toggle("off", "light", 12.5, True, True)
    assert plan == {"restart": True, "seek_to": 12.5, "budget_s": 2.0, "reason": "audio_filter_changed",
                    "video": "copy", "audio": "transcode"}


def test_toggle_disabling_returns_to_direct_play_only_when_direct():
    assert nm.toggle("strong", "off", 3, True, True)["audio"] == "copy"
    assert nm.toggle("strong", "off", 3, False, True)["audio"] == "transcode"


def test_toggle_video_and_position_rules():
    assert nm.toggle("off", "light", 1, False, False)["video"] == "none"
    assert nm.toggle("off", "light", 1, False, True, audio_only_cast=True)["video"] == "none"
    assert nm.toggle("off", "light", -9, False, True)["seek_to"] == 0.0
    assert nm.toggle("light", "strong", "7", False, True)["seek_to"] == 7.0


def test_rooms_without_path_is_memory_only(tmp_path):
    r = nm.Rooms()
    r.set("lounge", "light")
    assert r.path is None and r.level("lounge", 0) == "light"
    assert list(tmp_path.iterdir()) == []


def test_rooms_unknown_room_is_off():
    assert nm.Rooms().level("nowhere", 12) == "off"


def test_rooms_set_cleans_level_and_keeps_existing_when_level_omitted():
    r = nm.Rooms()
    r.set("a", "nonsense")
    assert r.d["a"]["level"] == "off"
    r.set("a", "strong")
    r.set("a", auto=(60, 120))
    assert r.d["a"]["level"] == "strong" and r.d["a"]["auto"] == [60, 120]
    r.set("a", level=None, auto=None)
    assert r.d["a"]["auto"] is None


def test_rooms_set_auto_level_never_off():
    r = nm.Rooms()
    r.set("a", auto=(0, 60), auto_level="off")
    assert r.d["a"]["auto_level"] == "light"
    r.set("a", auto_level="strong")
    assert r.d["a"]["auto_level"] == "strong"
    r.set("a", auto_level="bogus")
    assert r.d["a"]["auto_level"] == "off"       # unknown values clean to "off"; only an explicit "off" maps to light


def test_rooms_explicit_level_beats_quiet_hours():
    r = nm.Rooms()
    r.set("a", "strong", auto=(0, 1439), auto_level="light")
    assert r.level("a", 600) == "strong"


def test_rooms_quiet_hours_apply_when_manual_level_is_off():
    r = nm.Rooms()
    r.set("a", "off", auto=(1320, 420), auto_level="strong")
    assert r.level("a", 1400) == "strong" and r.level("a", 100) == "strong"
    assert r.level("a", 720) == "off"
    r.set("b", "off")
    assert r.level("b", 1400) == "off"


def test_rooms_tolerates_hand_edited_entries():
    r = nm.Rooms()
    r.d["x"] = {"level": "loud"}
    assert r.level("x", 0) == "off"
    r.d["y"] = {"auto": [0, 100], "auto_level": "weird"}
    assert r.level("y", 50) == "off"
    r.d["z"] = {}
    assert r.level("z", 0) == "off"


def test_rooms_persists_and_reloads(tmp_path):
    p = tmp_path / "night.json"
    r = nm.Rooms(p)
    r.set("lounge", "light", auto=(1320, 420))
    again = nm.Rooms(p)
    assert again.level("lounge", 0) == "light" and again.d["lounge"]["auto"] == [1320, 420]


@pytest.mark.parametrize("content", ["{bad json", "[1, 2]", '"str"', ""])
def test_rooms_bad_files_start_empty(tmp_path, content):
    p = tmp_path / "night.json"
    p.write_text(content, encoding="utf-8")
    r = nm.Rooms(p)
    assert r.d == {}
    assert r.level("anything", 0) == "off"


def test_rooms_read_errors_start_empty(tmp_path, monkeypatch):
    def boom(self, *a, **k):
        raise OSError("denied")
    monkeypatch.setattr(nm.store.Store, "read", boom)
    assert nm.Rooms(tmp_path / "n.json").d == {}


def test_rooms_non_dict_read_is_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(nm.store.Store, "read", lambda self, *a, **k: ["not", "a", "dict"])
    assert nm.Rooms(tmp_path / "n.json").d == {}


def test_rooms_save_goes_through_store_write(tmp_path, monkeypatch):
    written = []
    monkeypatch.setattr(nm.store.Store, "write", lambda self, data, **k: written.append(json.loads(json.dumps(data))))
    r = nm.Rooms(tmp_path / "n.json")
    r.set("a", "light")
    assert written and written[-1]["a"]["level"] == "light"
