"""lyrics_sync: LRC/enhanced-LRC parsing limits, lookup boundaries, sidecars, offsets."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import lyrics_sync as ly


def test_empty_and_none_input():
    for v in (None, "", "﻿", "\n\n"):
        p = ly.parse(v)
        assert p == {"synced": False, "lines": [], "meta": {}}


def test_basic_synced_sorted_with_meta_and_bom():
    p = ly.parse("﻿[ar: Me ]\n[00:20.5]b\n[00:10]a\n\n[01:05:250]c")
    assert p["synced"] is True and p["meta"] == {"ar": "Me"}
    assert [(ln["t"], ln["text"]) for ln in p["lines"]] == [(10.0, "a"), (20.5, "b"), (65.25, "c")]


def test_repeated_leading_stamps_expand_and_midline_stamp_not_leading():
    p = ly.parse("[00:10.00][01:30.00] chorus\n[00:05] x [00:06] y")
    assert [(ln["t"], ln["text"]) for ln in p["lines"]] == [
        (5.0, "x [00:06] y"), (10.0, "chorus"), (90.0, "chorus")]


def test_offset_meta_shifts_and_clamps_at_zero_and_bad_offset_ignored():
    p = ly.parse("[offset:500]\n[00:00.10]a\n[00:02]b")
    assert [ln["t"] for ln in p["lines"]] == [0.6, 2.5]
    p = ly.parse("[offset:-5000]\n[00:01]a\n[00:09]b")
    assert [ln["t"] for ln in p["lines"]] == [0.0, 4.0]
    p = ly.parse("[offset:abc]\n[00:01]a")
    assert p["lines"][0]["t"] == 1.0 and p["meta"]["offset"] == "abc"


def test_unsynced_text_returned_static_and_malformed_skipped():
    p = ly.parse("line one\n[broken\nline two\nmid [00:01] stamp")
    assert p["synced"] is False
    assert [ln["text"] for ln in p["lines"]] == ["line one", "line two"]
    assert all(ln["t"] is None and ln["words"] == [] for ln in p["lines"])


def test_enhanced_words_and_plain_text():
    p = ly.parse("[00:10.00]<00:10.00>Hello <00:11.00>world")
    line = p["lines"][0]
    assert line["text"] == "Hello world"
    assert line["words"] == [{"t": 10.0, "text": "Hello "}, {"t": 11.0, "text": "world"}]


def test_enhanced_leading_untimed_text_dropped_from_timed_words():
    line = ly.parse("[00:10]intro <00:11.5>word")["lines"][0]
    assert line["words"] == [{"t": 11.5, "text": "word"}]
    assert line["text"] == "intro word"


def test_line_length_and_line_count_and_byte_limits(monkeypatch):
    assert len(ly.parse("[00:01]" + "x" * 900)["lines"][0]["text"]) == ly.MAX_LINE_CHARS
    assert len(ly.parse("y" * 900)["lines"][0]["text"]) == ly.MAX_LINE_CHARS
    monkeypatch.setattr(ly, "MAX_LINES", 3)
    p = ly.parse("\n".join(f"[00:0{i}]l{i}" for i in range(8)))
    assert len(p["lines"]) == 3
    p = ly.parse("\n".join(f"plain{i}" for i in range(8)))
    assert len(p["lines"]) == 3
    monkeypatch.setattr(ly, "MAX_BYTES", 12)
    assert [ln["text"] for ln in ly.parse("[00:01]ab\n[00:02]cd")["lines"]] == ["ab"]


SYNCED = ly.parse("[00:10]a\n[00:20]<00:20>x <00:22>y\n[00:30]c")


@pytest.mark.parametrize("pos,line", [(0, None), (9.99, None), (10, 0), (19.99, 0), (20, 1), (99, 2)])
def test_current_line_boundaries(pos, line):
    assert ly.current(SYNCED, pos)["line"] == line


def test_current_word_and_offset_clamp():
    assert ly.current(SYNCED, 21) == {"line": 1, "word": 0}
    assert ly.current(SYNCED, 22) == {"line": 1, "word": 1}
    assert ly.current(SYNCED, 19.5, offset=1.0)["line"] == 1
    assert ly.current(SYNCED, 5, offset=100)["line"] == 0        # clamped to +5 s
    assert ly.current(SYNCED, 14, offset=-100)["line"] is None   # clamped to -5 s -> 9 s
    assert ly.current(SYNCED, 10)["word"] is None                # line without word timing


def test_current_unsynced():
    assert ly.current(ly.parse("just text"), 5) == {"line": None, "word": None}
    assert ly.current({}, 5) == {"line": None, "word": None}


def test_pick_sidecar_preference_order_and_fallbacks():
    names = ["Song.lrc", "song.FR.lrc", "Song.en.lrc", "other.lrc", "Song.txt"]
    assert ly.pick_sidecar(names, "Song") == "Song.en.lrc"
    assert ly.pick_sidecar(names, "Song", "fr") == "song.FR.lrc"
    assert ly.pick_sidecar(["Song.lrc", "Song.de.lrc"], "song") == "Song.lrc"
    assert ly.pick_sidecar(["Song.de.lrc", "Song.cs.lrc"], "song") == "Song.cs.lrc"
    assert ly.pick_sidecar(["songbook.lrc", "x.txt"], "song") is None
    assert ly.pick_sidecar([], "song") is None


def test_to_payload_strips_meta():
    p = ly.to_payload(SYNCED)
    assert set(p) == {"synced", "lines"} and p["lines"][0] == {"t": 10.0, "text": "a", "words": []}


def test_offsets_in_memory_clamp_zero_removal_and_rounding():
    o = ly.Offsets()
    assert o.get("k") == 0.0
    assert o.set("k", 1.23456) == 1.23
    assert o.set("k", 99) == 5.0 and o.set("k", -99) == -5.0
    assert o.set("k", 0) == 0.0 and "k" not in o.d
    with pytest.raises(ValueError):
        o.set("k", "x")


def test_offsets_evict_oldest_beyond_5000():
    o = ly.Offsets()
    for i in range(5001):
        o.set(f"k{i}", 1.0)
    assert len(o.d) == 5000 and "k0" not in o.d and "k5000" in o.d


def test_offsets_persist_and_survive_corrupt_file(tmp_path):
    path = tmp_path / "off.json"
    ly.Offsets(path).set("a", 2.5)
    assert ly.Offsets(path).get("a") == 2.5
    path.write_text("{not json")
    assert ly.Offsets(path).d == {}
    path.write_text('{"a": "nan?x"}')
    assert ly.Offsets(path).d == {}
