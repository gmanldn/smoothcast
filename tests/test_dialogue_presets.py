"""Dialogue preset workflow (#6225): model rules, persistence, and measured static gain curve."""
from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import dialogue_compressor as dc
import dialogue_presets as dp


def test_save_load_delete_and_reserved_names():
    book = dp.save_preset(dp.empty_book(), "  My  Voice ", {"ratio": 99, "threshold_db": -30})
    assert book["active"] == "My  Voice" and dp.settings_of(book, "My  Voice")["ratio"] == 20.0
    assert dp.save_preset(book, "my  voice", {"ratio": 2, "threshold_db": -10})["user"]["My  Voice"]["ratio"] == 2
    for bad in ("", "   ", "Broadcast", "WARM"):
        with pytest.raises(ValueError):
            dp.save_preset(book, bad, {})
    assert dp.delete_preset(book, "My  Voice")["active"] == "broadcast"
    full = dp.empty_book()
    for i in range(dp.MAX_USER):
        full = dp.save_preset(full, f"p{i}", {})
    with pytest.raises(ValueError):
        dp.save_preset(full, "one more", {})


def test_previous_next_wraps_over_builtin_then_user_and_recovers_unknown_active():
    book = dp.save_preset(dp.save_preset(dp.empty_book(), "zed", {}), "Alpha", {})
    assert dp.keys(book) == [
        "dialogue_spikes", "broadcast", "warm", "cinema", "late_night", "spoken_word", "music_gentle",
        "Alpha", "zed",
    ]
    book = {**book, "active": "dialogue_spikes"}
    assert dp.step(book, -1)["active"] == "zed"
    assert dp.step({**book, "active": "zed"}, 1)["active"] == "dialogue_spikes"
    assert dp.step({**book, "active": "gone"}, 1)["active"] == "dialogue_spikes"


def test_ab_slots_are_honest_when_empty_and_clamped_when_filled():
    book = dp.empty_book()
    assert dp.compare(book, "a") is None
    book = dp.store_ab(book, "b", {"ratio": 500})
    assert dp.compare(book, "b")["ratio"] == 20.0 and dp.compare(book, "a") is None
    with pytest.raises(ValueError):
        dp.store_ab(book, "c", {})


def test_copy_paste_round_trip_and_rejects_foreign_or_oversized_text():
    settings = dc.settings_for("warm")
    assert dp.import_text(dp.export_text(settings)) == settings
    for bad in ("", "nope", "[]", json.dumps({"format": "x", "settings": {}}), "x" * 5000, None):
        with pytest.raises(ValueError):
            dp.import_text(bad)
    hostile = json.dumps({"format": dp.CLIP_TAG, "settings": {"ratio": "1e999", "mix": -4}})
    assert dp.import_text(hostile)["mix"] == 0.0


def test_persistence_round_trip_and_corrupt_file_degrades_to_empty(tmp_path):
    path = tmp_path / "sub" / "book.json"
    book = dp.store_ab(dp.save_preset(dp.empty_book(), "mine", {"ratio": 3, "threshold_db": -20}), "a", {})
    dp.save_book(path, book)
    assert dp.load_book(path) == book
    assert [p.name for p in path.parent.iterdir()] == ["book.json"]
    path.write_text("{not json")
    assert dp.load_book(path) == dp.empty_book()
    path.write_text(json.dumps({"user": {"x": {"ratio": 1e9}, "": {}, "Warm": {}}, "active": "ghost", "evil": 1}))
    loaded = dp.load_book(path)
    assert list(loaded["user"]) == ["x"] and loaded["user"]["x"]["ratio"] == 20.0
    assert loaded["active"] == "broadcast" and "evil" not in loaded
    assert dp.load_book(tmp_path / "missing.json") == dp.empty_book()


def test_static_gain_curve_shape():
    s = dict(threshold_db=-24, ratio=4, knee_db=0, makeup_db=0)
    assert dp_gain(s, -40) == 0.0
    assert dp_gain(s, -4) == pytest.approx(-15.0)       # 20 dB over, 4:1 removes 15 dB
    assert dp_gain(dict(s, makeup_db=4), -40) == pytest.approx(4.0)
    assert dp_gain(dict(s, mix=0.0), -4) == 0.0 and dp_gain({}, -4) == 0.0
    soft = dict(s, knee_db=6)
    assert dp_gain(soft, -24) == pytest.approx(-0.5625)  # centre of knee
    assert dp_gain(soft, -30) == 0.0


def dp_gain(settings, level):
    return dc.static_gain_db(settings, level)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_predicted_gain_reduction_matches_decoded_ffmpeg_output():
    settings = dict(threshold_db=-24, ratio=4, attack_ms=1, release_ms=50, knee_db=0, makeup_db=0)
    for level in (-40, -12, -6):
        amp = 10 ** (level / 20) * 8   # lavfi sine peaks at 0.125
        cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=2",
               "-af", ",".join([f"volume={amp}"] + dc.filter_args(settings, limiter=False)),
               "-f", "s16le", "-ac", "1", "-"]
        data = subprocess.run(cmd, capture_output=True, check=True).stdout
        vals = struct.unpack(f"<{len(data) // 2}h", data)
        out = 20 * math.log10(max(abs(v) for v in vals[len(vals) // 2:]) / 32768.0)
        assert out - level == pytest.approx(dc.static_gain_db(settings, level), abs=1.0)


def test_look_alike_preset_names_are_one_preset():
    """An accent typed composed or decomposed, or a doubled space, names the same preset."""
    book = dp.save_preset(dp.empty_book(), "Café Voice", {"ratio": 3})
    book = dp.save_preset(book, "Café Voice", {"ratio": 5})
    assert list(book["user"]) == ["Café Voice"]
    assert book["user"]["Café Voice"]["ratio"] == dc.clamp({"ratio": 5})["ratio"]
    book = dp.save_preset(book, "Café   Voice", {"ratio": 4})
    assert list(book["user"]) == ["Café Voice"]
    assert book["active"] == "Café Voice"


def test_distinct_preset_names_stay_distinct_and_reserved_names_still_refuse():
    book = dp.save_preset(dp.empty_book(), "Café", {})
    book = dp.save_preset(book, "Cafe", {})
    assert sorted(book["user"]) == ["Cafe", "Café"]
    with pytest.raises(ValueError, match="reserved"):
        dp.save_preset(book, "BROADCAST", {})
