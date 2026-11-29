from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import generate_test_media as media


ALL_ENCODERS = {
    "libx264", "libx265", "libvpx-vp9", "libsvtav1", "libaom-av1",
    "aac", "ac3", "eac3", "libopus", "flac", "srt",
}


def test_encoder_parser_handles_ffmpeg_audio_video_and_subtitle_rows(monkeypatch):
    monkeypatch.setattr(media.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=" V....D libx264 H.264\n A..... aac AAC\n S..... srt SubRip\n", stderr=""))
    assert media.available_encoders() == {"libx264", "aac", "srt"}


def test_generation_is_local_deterministic_and_reports_missing_optional_encoders(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(media, "available_encoders", lambda _ffmpeg: ALL_ENCODERS)

    def fake_run(command, **_kwargs):
        commands.append(tuple(command))
        Path(command[-1]).write_bytes(b"fixture")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    generated, skipped = media.generate(tmp_path, duration=3, long_duration=30)
    first_commands = list(commands)
    assert not skipped
    assert "h264-1080p.mp4" in generated and "h264-4k.mp4" in generated
    assert "long-pause-h264.mp4" in generated and "end-of-media.mp4" in generated
    assert {name for name in generated if name.startswith("audio-")} == {
        "audio-aac.m4a", "audio-ac3.mka", "audio-eac3.mka", "audio-opus.mka", "audio-flac.mka"}
    assert "subtitles.srt" in generated and "embedded-text-subs.mkv" in generated
    assert (tmp_path / "subtitles.srt").read_text(encoding="utf-8").startswith("1\n00:00:00,000")
    assert all("-f" in command and "lavfi" in command for command in first_commands)

    commands.clear()
    media.generate(tmp_path, duration=3, long_duration=30)
    assert commands == first_commands

    monkeypatch.setattr(media, "available_encoders", lambda _ffmpeg: {"libx264", "aac", "srt"})
    _generated, skipped = media.generate(tmp_path, duration=3, long_duration=30)
    assert any("libx265" in item for item in skipped)
    assert any("libvpx-vp9" in item for item in skipped)
    assert any("libaom-av1" in item for item in skipped)


def test_dry_run_does_not_write_fixture_files(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "available_encoders", lambda _ffmpeg: ALL_ENCODERS)
    monkeypatch.setattr(media.subprocess, "run", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("dry-run must not invoke FFmpeg")))
    generated, skipped = media.generate(tmp_path, dry_run=True)
    assert not skipped and "h264-1080p.mp4" in generated
    assert list(tmp_path.iterdir()) == []


def test_generator_rejects_unbounded_durations(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "available_encoders", lambda _ffmpeg: ALL_ENCODERS)
    for kwargs in ({"duration": 0}, {"duration": 31}, {"duration": 3, "long_duration": 2},
                   {"duration": 3, "long_duration": 3601}):
        try:
            media.generate(tmp_path, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid duration values: {kwargs}")
