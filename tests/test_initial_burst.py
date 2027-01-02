"""Casts start sooner with an initial readrate burst, never on a growing upload (#686)."""
import json
import os
import types

import pytest

import ffmpeg_compat
import streamer


def test_burst_needs_a_verified_ffmpeg_6_1(monkeypatch):
    monkeypatch.setattr(ffmpeg_compat, "_verified", {})
    assert ffmpeg_compat.initial_burst_args() == []
    monkeypatch.setattr(ffmpeg_compat, "_verified", {("ff", 1, 2): (5, 0)})
    assert ffmpeg_compat.initial_burst_args() == []
    monkeypatch.setattr(ffmpeg_compat, "_verified", {("ff", 1, 2): (7, 1)})
    assert ffmpeg_compat.initial_burst_args() == ["-readrate_initial_burst", "10"]


def test_arriving_guest_uploads_never_burst_but_finished_ones_do(monkeypatch, tmp_path):
    # #686 keeps a growing upload behind -readrate; #2389: a finished upload
    # in the same folder is an ordinary file and gets the start-up burst.
    import growing_http
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(streamer.paths, "config_dir", lambda: tmp_path / "config")
    uploads = tmp_path / streamer.paths.APP_DIR / "portal-uploads"
    assert streamer._may_still_be_arriving(uploads / "a.partial") is True
    assert streamer._may_still_be_arriving(uploads / "a.mkv") is False
    assert growing_http.register(uploads / "b.mkv", object())
    try:
        assert streamer._may_still_be_arriving(uploads / "b.mkv") is True
    finally:
        growing_http.unregister(uploads / "b.mkv")
    assert streamer._may_still_be_arriving(tmp_path / "Films" / "a.mkv") is False


def test_configured_guest_uploads_never_burst(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(streamer.paths, "config_dir", lambda: tmp_path / "config")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    requested = tmp_path / "external-storage"
    requested.mkdir()
    (config_dir / "config.json").write_text(
        json.dumps({"storage_folder": str(requested)}), encoding="utf-8",
    )

    upload = requested / "smoothcast-storage" / "portal-uploads" / "a.partial"
    assert streamer._may_still_be_arriving(upload) is True
    assert streamer._may_still_be_arriving(upload.with_suffix(".mkv")) is False
    assert streamer._may_still_be_arriving(tmp_path / "Films" / "a.mkv") is False


def _uploads(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(streamer.paths, "config_dir", lambda: tmp_path / "config")
    uploads = tmp_path / streamer.paths.APP_DIR / "portal-uploads"
    uploads.mkdir(parents=True)
    return uploads


def test_a_finished_upload_still_cast_under_its_staging_name_bursts(monkeypatch, tmp_path):
    # #10597: an early cast keeps the .partial name; its final name is a hard link to it.
    uploads = _uploads(monkeypatch, tmp_path)
    staging = uploads / "a.partial"
    staging.write_bytes(b"film")
    assert streamer._may_still_be_arriving(staging) is True
    (uploads / "a.mkv").write_bytes(b"film")  # equal bytes, another file: proves nothing
    assert streamer._may_still_be_arriving(staging) is True
    (uploads / "a.mkv").unlink()
    try:
        os.link(staging, uploads / "a.mkv")
    except OSError:
        pytest.skip("this filesystem has no hard links")
    assert streamer._may_still_be_arriving(staging) is False


def test_a_registered_upload_bursts_only_once_every_byte_arrived(monkeypatch, tmp_path):
    import growing_http
    path = _uploads(monkeypatch, tmp_path) / "b.mkv"
    done = []
    source = types.SimpleNamespace(complete=lambda: bool(done))
    assert growing_http.register(path, source)
    try:
        assert streamer._may_still_be_arriving(path) is True
        done.append(True)
        assert streamer._may_still_be_arriving(path) is False
    finally:
        growing_http.unregister(path)


class _Started(Exception):
    """The encoder's command was built; nothing was started."""


def _encoder_command(monkeypatch, tmp_path, media, offset=0, **choice):
    """What ``start_transcode`` would run FFmpeg with."""
    monkeypatch.setattr(ffmpeg_compat, "_verified", {("ff", 1, 2): (7, 1)})
    root = tmp_path / "stream"
    root.mkdir()
    for name, path in (("ROOT", root), ("FFMPEG_LOG", root / "ffmpeg.log"), ("PROGRESS_FILE", root / "progress.log")):
        monkeypatch.setattr(streamer, name, path)
    monkeypatch.setattr(streamer, "host_ip", lambda *_a: "192.168.1.9")
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: (7, 1))
    monkeypatch.setattr(streamer.media_tools, "resolve_media_tool", lambda tool: tool)
    monkeypatch.setattr(streamer.video_policy, "load_flags", lambda: (False, False))
    commands = []

    def popen(command, **_kwargs):
        commands.append(command)
        raise _Started

    session = streamer.Session()
    session.used_software_fallback = True
    monkeypatch.setattr(streamer.subprocess, "Popen", popen)
    with pytest.raises(_Started):
        session.start_transcode(media, offset, device="TV", quality="balanced", audio_profile="original",
                                title="Film", **{"subs_file": None, "burn_subs": False, **choice})
    return commands[-1]


def _film_from(source, **facts):
    from pathlib import Path
    return streamer.MediaInfo(path=Path("film.mkv"), duration=120, vcodec="h264", acodec="aac", pix_fmt="yuv420p",
                              width=1280, height=720, fps=24, browser_source=source, **facts)


class _Elsewhere:
    """A whole film that another computer holds, as the decoder sees it."""
    is_mesh_source, holder_name, total = True, None, 1024

    def input_url(self):
        return "http://127.0.0.1:12345/token"


@pytest.mark.parametrize("offset", [0, 60])
def test_a_film_another_computer_holds_bursts_from_its_start_and_after_a_jump(monkeypatch, tmp_path, offset):
    command = _encoder_command(monkeypatch, tmp_path, _film_from(_Elsewhere()), offset)
    at = command.index("-readrate_initial_burst")
    assert command[at + 1] == "10" and at < command.index("-i")
    assert command[command.index("-ss") + 1] == str(float(offset))
    assert command[command.index("-i") + 1] == "http://127.0.0.1:12345/token"


def test_a_film_from_the_homes_media_server_bursts_too(monkeypatch, tmp_path):
    import server_film_play
    feed = server_film_play.Feed(1024, lambda first, count, _s: (b"x" * count, 1024))
    source = server_film_play.CastSource(feed, "Film", 0.0, lambda: None)
    try:
        assert "-readrate_initial_burst" in _encoder_command(monkeypatch, tmp_path, _film_from(source))
    finally:
        source.close()


def test_a_film_still_read_from_a_browser_never_bursts(monkeypatch, tmp_path):
    from browser_range_transport import RangeRegistry
    registry = RangeRegistry()
    try:
        source = registry.create("a" * 64, 8)
        command = _encoder_command(monkeypatch, tmp_path, _film_from(source))
        assert command[command.index("-readrate") + 1] == "1" and "-readrate_initial_burst" not in command
    finally:
        registry.close()
