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
