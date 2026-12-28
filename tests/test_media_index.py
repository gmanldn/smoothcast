"""Probe summary parsing and the media index store (#423, #2071); fake ffprobe only."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
import shutil
import subprocess

import pytest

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


def test_duration_fallback_ignores_cover_art_subtitles_and_data():
    data = {"format": {"duration": "N/A"}, "streams": [
        {"index": 0, "codec_type": "video", "disposition": {"attached_pic": 1},
         "duration": "0.04"},
        {"index": 1, "codec_type": "subtitle", "duration": "0.5"},
        {"index": 2, "codec_type": "data", "duration": "100"},
        {"index": 3, "codec_type": "audio", "duration": "42.5"},
    ]}
    summary = parse_probe(data)
    assert summary.duration == 42.5 and summary.video_stream is None
    # Nonplayable tracks alone do not establish a finite media timeline.
    data["streams"].pop()
    assert parse_probe(data) is None


def test_duration_ticks_respect_container_and_selected_video_priority():
    data = probe(duration="N/A")
    data["streams"][0].update(duration_ts=90001, time_base="1/90000")
    data["streams"][1].update(duration="2")
    assert parse_probe(data).duration == 90001 / 90000
    data["streams"][0]["tags"] = {"DURATION": "00:00:03.500"}
    assert parse_probe(data).duration == 3.5
    data["streams"][0]["duration"] = "4"
    assert parse_probe(data).duration == 4
    data["format"]["duration"] = "5"
    assert parse_probe(data).duration == 5


@pytest.mark.parametrize("ticks,base", [
    (True, "1/48000"), (-1, "1/48000"), (0, "1/48000"),
    (48000, "1/0"), (48000, "-1/48000"), (48000, "1/4800000000000000"),
    (48000, None), (2**63, "1/48000"),
])
def test_invalid_duration_clock_remains_unknown(ticks, base):
    data = {"streams": [{"index": 0, "codec_type": "audio",
                         "duration_ts": ticks, "time_base": base}]}
    assert parse_probe(data) is None


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
def test_real_audio_duration_clock_recovers_missing_decimal_duration(tmp_path):
    path = tmp_path / "sample.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000", "-t", "1.25",
                    "-c:a", "pcm_s16le", str(path)], check=True, timeout=15)
    data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_format", "-show_streams",
        "-of", "json", str(path),
    ], timeout=15))
    measured = float(data["format"].pop("duration"))
    data["streams"][0].pop("duration", None)
    summary = parse_probe(data)
    assert measured == summary.duration == 1.25
    assert summary.video_stream is None
    assert summary.end == summary.start + summary.duration


@pytest.mark.parametrize("code", ["media.probe_limit", "media.probe_failed"])
def test_a_refused_probe_is_never_stored_and_the_next_one_runs_again(tmp_path, code):
    """#8238: a probe stopped at a limit must not be remembered as an answer."""
    from media_probe_runner import StreamPreparationError
    index, key, calls = media_index.MediaIndexStore(tmp_path / "index"), "a" * 64, []

    def refused(path, *, cancel=None):
        calls.append(path)
        raise StreamPreparationError("refused", code=code)

    for _ in range(2):
        with pytest.raises(StreamPreparationError):
            media_index.run_probe("film.mkv", runner=refused, index=index, key=key)
    assert len(calls) == 2 and index.get(key) is None
    assert not list(tmp_path.rglob("*.json"))
