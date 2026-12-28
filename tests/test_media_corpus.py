"""The real-media corpus is what its manifest says it is (#9201)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import media_corpus as corpus

corpus_maker, media_corpus = corpus.corpus_maker, corpus.media_corpus  # the fixture

# The first test pays for the whole session-wide corpus build (minutes on a loaded host).
pytestmark = [pytest.mark.integration, pytest.mark.timeout(600)]

# name: (video codec, width, height, audio codec, channels, subtitle codecs)
EXPECTED = {
    "h264_high40_1080p30_aac.mp4": ("h264", 1920, 1080, "aac", 2, []),
    "h264_high42_1080p60_aac.mkv": ("h264", 1920, 1080, "aac", 2, []),
    "hevc_main10_2160p24_hdr10_eac3.mkv": ("hevc", 3840, 2160, "eac3", 6, []),
    "hevc_main_1080p30_ac3.mp4": ("hevc", 1920, 1080, "ac3", 6, []),
    "vp9_1080p30_opus.webm": ("vp9", 1920, 1080, "opus", 2, []),
    "av1_1080p30_opus.mkv": ("av1", 1920, 1080, "opus", 2, []),
    "mpeg2_576i25_mp2.ts": ("mpeg2video", 720, 576, "mp2", 2, []),
    "h264_vfr.mkv": ("h264", 1280, 720, "aac", 2, []),
    "h264_rotated_720x405.mov": ("h264", 720, 405, "aac", 2, []),
    "h264_multitrack_text_subs.mkv": ("h264", 1280, 720, "aac", 2, ["subrip", "ass"]),
    "h264_dvd_bitmap_subs.mkv": ("h264", 1280, 720, "aac", 2, ["dvd_subtitle"]),
    "flac_stereo.flac": (None, None, None, "flac", 2, []),
    "mp3_stereo.mp3": (None, None, None, "mp3", 2, []),
}


@pytest.mark.parametrize("made, seconds, limit, code", [
    (13, 60, ["--limit", "90"], 0), (13, 91, ["--limit", "90"], 1), (13, 400, [], 0), (9, 5, [], 1)])
def test_the_script_reports_the_system_and_time_and_enforces_the_limit(
        monkeypatch, capsys, tmp_path, made, seconds, limit, code):
    files = [{"name": f"f{n}", "generated": n < made, "reason": "no encoder"} for n in range(13)]
    clock = iter((0.0, float(seconds)))
    monkeypatch.setattr(corpus_maker, "generate", lambda out: {"files": files})
    monkeypatch.setattr(corpus_maker, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    assert corpus_maker.main(["--out", str(tmp_path), *limit]) == code
    assert f"{made} of 13 files in {seconds}.0 s on {corpus_maker.system()}" in capsys.readouterr().out


def _ffprobe(path, *arguments):
    return json.loads(corpus_maker._run(
        ["ffprobe", "-v", "error", "-of", "json", *arguments, str(path)]))


def test_every_file_is_listed_and_skips_say_why(media_corpus):
    entries = {entry["name"]: entry for entry in media_corpus["files"]}
    assert set(entries) == set(EXPECTED)
    assert all(e["generated"] or e["reason"] for e in entries.values())
    assert sum(e["generated"] for e in entries.values()) >= 10
    on_disk = json.loads((media_corpus["directory"] / "manifest.json").read_text("utf-8"))
    assert on_disk["files"] == media_corpus["files"]


def test_generated_files_match_the_manifest_and_the_specification(media_corpus):
    for entry in media_corpus["files"]:
        if not entry["generated"]:
            continue
        name = entry["name"]
        facts = corpus_maker.probe(media_corpus["directory"] / name)
        assert {key: entry[key] for key in facts} == facts, name
        assert (facts["video_codec"], facts["width"], facts["height"], facts["audio_codec"],
                facts["channels"], facts["subtitle_codecs"]) == EXPECTED[name], name


def test_the_properties_encoders_would_otherwise_drop(media_corpus):
    entries = {e["name"]: e for e in media_corpus["files"] if e["generated"]}
    directory = media_corpus["directory"]

    def video(name):
        return _ffprobe(directory / name, "-select_streams", "v", "-show_streams")["streams"][0]

    for name, profile, level in (("h264_high40_1080p30_aac.mp4", "High", 40),
                                 ("h264_high42_1080p60_aac.mkv", "High", 42)):
        if name in entries:
            assert (entries[name]["profile"], entries[name]["level"]) == (profile, level)
    name = "hevc_main10_2160p24_hdr10_eac3.mkv"
    if name in entries:
        stream = video(name)
        assert (stream["profile"], stream["pix_fmt"]) == ("Main 10", "yuv420p10le")
        assert (stream["color_primaries"], stream["color_transfer"], stream["color_space"]) == (
            "bt2020", "smpte2084", "bt2020nc")
    if "mpeg2_576i25_mp2.ts" in entries:
        assert video("mpeg2_576i25_mp2.ts")["field_order"] in {"tt", "tb"}
    name = "h264_dvd_bitmap_subs.mkv"
    if name in entries:
        data = _ffprobe(directory / name, "-select_streams", "s",
                        "-show_entries", "packet=pts_time,duration_time:format=duration")
        assert float(data["format"]["duration"]) == pytest.approx(10, abs=0.1)
        packet, = data["packets"]
        assert float(packet["pts_time"]) == pytest.approx(1, abs=0.05)
        assert float(packet["duration_time"]) == pytest.approx(3, abs=0.05)
    if "h264_vfr.mkv" in entries:
        packets = _ffprobe(directory / "h264_vfr.mkv", "-select_streams", "v",
                           "-show_entries", "packet=pts_time")["packets"]
        times = sorted(float(p["pts_time"]) for p in packets)
        assert len({round(b - a, 2) for a, b in zip(times, times[1:])}) > 1
    if "h264_rotated_720x405.mov" in entries:
        data = video("h264_rotated_720x405.mov")["side_data_list"]
        assert any(abs(int(item.get("rotation", 0))) == 90 for item in data)


def test_hd_video_has_ten_seconds_of_evenly_spaced_frames(media_corpus):
    rates = {
        "h264_high40_1080p30_aac.mp4": 30,
        "h264_high42_1080p60_aac.mkv": 60,
        "hevc_main10_2160p24_hdr10_eac3.mkv": 24,
        "hevc_main_1080p30_ac3.mp4": 30,
        "vp9_1080p30_opus.webm": 30,
        "av1_1080p30_opus.mkv": 30,
    }
    for entry in media_corpus["files"]:
        name = entry["name"]
        if not entry["generated"] or name not in rates:
            continue
        fps = rates[name]
        packets = _ffprobe(media_corpus["directory"] / name, "-select_streams", "v",
                           "-show_entries", "packet=pts_time")["packets"]
        times = sorted(float(packet["pts_time"]) for packet in packets)
        assert len(times) == 10 * fps, name
        # Matroska rounds timestamps to milliseconds. Allow a constant mux offset.
        assert all(abs(t - times[0] - i / fps) <= 0.0011 for i, t in enumerate(times)), name
