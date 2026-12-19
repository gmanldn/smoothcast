"""Boundary and type guards for watch_history validation (mutation survivors, Refs #5014)."""
from __future__ import annotations

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import watch_history as wh


def _entry(**over):
    base = {"path": "/f.mkv", "event": "stop", "position": 10.0, "at": 5.0, "source": "cast"}
    base.update(over)
    return base


def _rec(**kw):
    return wh.record([], "/f.mkv", "stop", kw.pop("position", 10.0), kw.pop("now", 5.0), **kw)[0]


def test_finite_numbers_reject_bool_text_nan_and_inf():
    for bad in (True, "5", float("nan"), float("inf"), -float("inf"), None, [1]):
        assert wh._finite(bad) is None, bad
    assert wh._finite(0) == 0.0 and wh._finite(2.5) == 2.5
    assert wh.clean_entry(_entry(position=True)) is None
    assert wh.clean_entry(_entry(position="5")) is None
    assert wh.clean_entry(_entry(at=float("nan"))) is None
    assert wh.record([], "/f", "stop", float("inf"), 1.0) == []
    assert wh.record([], "/f", "stop", 1.0, None) == []


def test_duration_bounds_are_exact():
    assert wh._duration(0) is None and wh._duration(-1) is None
    assert wh._duration(0.001) == 0.001
    assert wh._duration(1e12) == 1e12 and wh._duration(1e12 + 1e5) is None


def test_fingerprint_length_and_control_characters():
    assert wh._fingerprint("") is None and wh._fingerprint(5) is None
    assert wh._fingerprint("x" * wh.MAX_FINGERPRINT) == "x" * wh.MAX_FINGERPRINT
    assert wh._fingerprint("x" * (wh.MAX_FINGERPRINT + 1)) is None
    assert wh._fingerprint("a\x1fb") is None and wh._fingerprint("a\x7fb") is None
    assert wh._fingerprint("a b") == "a b"        # 0x20 is printable


def test_track_selection_rules():
    assert wh._track(0) == 0 and wh._track(1024) == 1024
    assert wh._track(-1) is None and wh._track(1025) is None
    assert wh._track(True) is None and wh._track(1.0) is None
    assert wh._track("  en  ") == "en"            # stripped
    assert wh._track("   ") is None and wh._track("") is None
    assert wh._track("a" * wh.MAX_TRACK_TEXT) == "a" * wh.MAX_TRACK_TEXT
    assert wh._track("a" * (wh.MAX_TRACK_TEXT + 1)) is None
    assert wh._track("a\x7fb") is None and wh._track("a\x1fb") is None


def test_watched_fraction_is_clamped_to_unit_interval():
    assert wh._watched(5.0, None) is None
    assert wh._watched(50.0, 100.0) == 0.5
    assert wh._watched(150.0, 100.0) == 1.0
    assert wh._watched(-5.0, 100.0) == 0.0


def test_clean_entry_limits_are_inclusive_and_event_source_are_required():
    assert wh.clean_entry(_entry(path="p" * wh.MAX_PATH)) is not None
    assert wh.clean_entry(_entry(path="p" * (wh.MAX_PATH + 1))) is None
    assert wh.clean_entry(_entry(path="")) is None
    assert wh.clean_entry(_entry(position=0.0)) is not None
    assert wh.clean_entry(_entry(position=-0.1)) is None
    assert wh.clean_entry(_entry(position=1e12)) is not None
    assert wh.clean_entry(_entry(position=1e12 + 1e5)) is None
    assert wh.clean_entry(_entry(at=0.0)) is not None and wh.clean_entry(_entry(at=-1.0)) is None
    assert wh.clean_entry(_entry(at=1e12)) is not None and wh.clean_entry(_entry(at=1e12 + 1e5)) is None
    assert wh.clean_entry(_entry(event="nope")) is None
    assert wh.clean_entry(_entry(source="tv")) is None
    assert wh.clean_entry(_entry(source=None)) is None


def test_clean_scans_a_bounded_window_and_stops_at_limit():
    assert wh.clean("nope") == [] and wh.clean(None) == []
    good = _entry()
    bad = {"path": 1}
    # invalid rows do not consume the limit: valid rows after a few bad ones are still found
    assert len(wh.clean([bad, bad, good], limit=1)) == 1
    assert len(wh.clean([bad] * 3 + [good] * 3, limit=2)) == 2
    assert len(wh.clean([good] * 5, limit=2)) == 2
    assert len(wh.clean([bad] * 8 + [good], limit=2)) == 0      # scan window is limit * 4
    assert len(wh.clean([bad] * 7 + [good], limit=2)) == 1


def test_record_normalises_inputs_instead_of_trusting_them():
    assert _rec(position=-5.0)["position"] == 0.0
    assert _rec(source="tv")["source"] == "cast"
    assert _rec(source="preview")["source"] == "preview"
    assert wh.record([], "/f", "stop", 1.0, float("nan")) == []
    assert wh.record([], "/f", "stop", "1", 1.0) == []
    assert len(wh.record([{"x": 1}] * 3, "/f", "stop", 1.0, 1.0, limit=2)) == 2


def test_latest_prefers_content_match_and_requires_fingerprint_only_for_path_match():
    import fingerprint as ident
    ck = "qh:" + "ab" * 16
    assert ident.valid_key(ck) == ck
    hist = [
        _entry(path="/old.mkv", content_key=ck, position=7.0, fingerprint="1:1"),
        _entry(path="/f.mkv", position=3.0, fingerprint="9:9"),
    ]
    assert wh.latest(hist, "/new.mkv", content_key=ck)["position"] == 7.0       # moved file found by content
    assert wh.latest(hist, "/f.mkv", fingerprint="1:1") is None                 # path match, wrong stat
    assert wh.latest(hist, "/f.mkv", fingerprint="9:9")["position"] == 3.0
    assert wh.latest(hist, "/old.mkv", fingerprint="other", content_key=ck)["position"] == 7.0
    assert wh.latest(hist, "/other.mkv") is None


def test_saved_position_prefers_the_positions_map_and_fingerprint_is_nanosecond(tmp_path=None):
    if tmp_path is None:
        import tempfile
        tmp_path = pathlib.Path(tempfile.mkdtemp())
    path = tmp_path / "a.mkv"
    path.write_bytes(b"abc")
    os.utime(path, ns=(1_000_000_123, 1_000_000_123))
    assert wh.fingerprint(path) == "3:1000000123"
    assert wh.fingerprint(tmp_path / "missing") is None
    cfg = {"positions": {str(path): 42.0},
           "watch_history": [_entry(path=str(path), position=7.0, fingerprint=wh.fingerprint(path))]}
    assert wh.saved_position(cfg, str(path)) == 42.0                    # positions map wins
    assert wh.saved_position({"watch_history": cfg["watch_history"]}, str(path)) == 7.0
