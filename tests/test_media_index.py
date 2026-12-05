"""Probe summary parsing and the media index store (#423, #2071); fake ffprobe only."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import media_index  # noqa: E402
from media_index import MediaIndexStore, MediaSummary, parse_probe  # noqa: E402


def probe(**fmt):
    return {"format": fmt, "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "h264", "disposition": {}},
        {"index": 1, "codec_type": "audio"}], "chapters": []}


def test_basic_duration_start_end():
    s = parse_probe(probe(duration="120.5", start_time="0.000000"))
    assert (s.duration, s.start, s.end, s.video_stream) == (120.5, 0.0, 120.5, 0)


def test_start_offset_moves_end():
    s = parse_probe(probe(duration="100", start_time="10.5"))
    assert (s.start, s.end) == (10.5, 110.5)


def test_na_duration_falls_back_to_mkv_tag_and_stream():
    data = probe(duration="N/A")
    data["streams"][1]["tags"] = {"DURATION": "00:01:30.500000000"}
    assert parse_probe(data).duration == 90.5
    data["streams"][0]["duration"] = "42"
    assert parse_probe(data).duration == 42.0


def test_negative_or_bad_start_is_zero():
    assert parse_probe(probe(duration="10", start_time="-1.2")).start == 0.0
    assert parse_probe(probe(duration="10", start_time="N/A")).start == 0.0


def test_video_start_used_when_format_has_none():
    data = probe(duration="10")
    data["streams"][0]["start_time"] = "1.4"
    assert parse_probe(data).start == 1.4


def test_cover_art_is_not_motion_video():
    data = {"format": {"duration": "5"}, "streams": [
        {"index": 0, "codec_type": "video", "disposition": {"attached_pic": 1}},
        {"index": 1, "codec_type": "audio"}]}
    assert parse_probe(data).video_stream is None


def test_chapters_clamped_sorted_and_end_fallback():
    data = probe(duration="N/A")
    data["chapters"] = [
        {"start_time": "30", "end_time": "60", "tags": {"title": "B"}},
        {"start_time": "0", "end_time": "30"},
        {"start_time": "70", "end_time": "60"},
        "junk"]
    s = parse_probe(data)
    assert s.duration == 60.0 and s.end == 60.0
    assert s.chapters == ((0.0, 30.0, "Chapter 1"), (30.0, 60.0, "B"))


def test_unusable_probe_is_none():
    for bad in (None, [], {}, probe(duration="0"), probe(duration="inf"), probe(duration="nan")):
        assert parse_probe(bad) is None


def test_run_probe_uses_runner_and_passes_cancel():
    seen = {}

    def runner(name, *, cancel):
        seen.update(name=name, cancel=cancel)
        return probe(duration="3")

    assert media_index.run_probe("/x/a.mkv", cancel="C", runner=runner).duration == 3.0
    assert seen == {"name": "/x/a.mkv", "cancel": "C"}


def test_content_key_adapter_is_opaque_and_validated():
    assert media_index.content_key("/a", hasher=lambda p: "qh:" + "a" * 32) == "qh:" + "a" * 32
    assert media_index.content_key("/a", hasher=lambda p: "../evil") is None

    def boom(_):
        raise OSError

    assert media_index.content_key("/a", hasher=boom) is None


def test_store_roundtrip_corruption_and_bad_keys(tmp_path):
    store = MediaIndexStore(tmp_path)
    summary = MediaSummary(10.0, 1.0, 11.0, 0, ((0.0, 5.0, "x"),))
    assert store.put("qh:abc", summary)
    assert store.get("qh:abc") == summary
    assert store.get("qh:missing") is None
    assert not store.put("../x", summary) and store.get("../x") is None
    (tmp_path / "qh_abc.json").write_text("{bad")
    assert store.get("qh:abc") is None
    (tmp_path / "qh_abc.json").write_text(json.dumps({"schema": 1, "duration": -1,
                                                       "start": 0, "end": 0}))
    assert store.get("qh:abc") is None
    store.delete("qh:abc")


def test_store_evicts_oldest(tmp_path):
    store = MediaIndexStore(tmp_path, max_entries=2)
    for i in range(3):
        store.put(f"k{i}", MediaSummary(1.0, 0.0, 1.0))
        os.utime(tmp_path / f"k{i}.json", (100 + i, 100 + i))
    store.put("k3", MediaSummary(1.0, 0.0, 1.0))
    assert store.get("k0") is None and store.get("k1") is None
    assert store.get("k2") is not None and store.get("k3") is not None


def test_default_probe_uses_leaf_runner_and_preserves_shared_errors(monkeypatch):
    import media_probe_runner
    import streamer
    calls = []
    def fake(path, *, cancel):
        calls.append((path, cancel))
        return {"format": {"duration": "123.5"}}
    monkeypatch.setattr(media_probe_runner, "_run_ffprobe_json", fake)
    cancel = object()
    assert media_index.run_probe("/x/example.mkv", cancel=cancel).duration == 123.5
    assert calls == [("/x/example.mkv", cancel)]
    assert streamer.StreamError is media_probe_runner.StreamError
    assert streamer.StreamPreparationError is media_probe_runner.StreamPreparationError
