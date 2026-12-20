"""Preflight frame-count ffprobe is bounded: hang and oversize fail cleanly (#8238)."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

import media_probe_runner
import preflight
import streamer

REAL = media_probe_runner._ffprobe_cancellable
HANG = "import time; time.sleep(30)"
FLOOD = "import sys; sys.stdout.write('x' * 5_000_000)"
OK = 'import sys; sys.stdout.write(\'{"streams":[{"nb_read_frames":"12"}]}\')'


def _media(root: Path) -> streamer.MediaInfo:
    path = root / "Movie.mkv"
    path.write_bytes(b"movie fixture")
    return streamer.MediaInfo(
        path=path, audio_tracks=1,
        audio_streams=[streamer.AudioTrack(0, "aac", 2, "eng")],
    )


def _ffmpeg_ok(args, **_kw):
    Path(args[-1]).write_bytes(b"matroska sample")
    return subprocess.CompletedProcess(args, 0, "", "")


def _check(tmp_path, code: str, timeout: float | None = None):
    def run(args, cancel, **kwargs):
        if timeout is not None:
            kwargs["timeout"] = timeout
        return REAL([sys.executable, "-c", code], cancel, **kwargs)
    with mock.patch.object(preflight.subprocess, "run", side_effect=_ffmpeg_ok), \
         mock.patch.object(media_probe_runner, "_ffprobe_cancellable", side_effect=run):
        return preflight.check_media(_media(tmp_path))


def test_preflight_probe_hang_times_out_without_leaking(tmp_path):
    before = threading.active_count()
    start = time.monotonic()
    with pytest.raises(preflight.PreflightError) as err:
        _check(tmp_path, HANG, timeout=0.3)
    assert time.monotonic() - start < 10
    assert err.value.code == "ffmpeg.decoder_failed"
    settle = time.monotonic() + 5
    while threading.active_count() > before + 1 and time.monotonic() < settle:
        threading.Event().wait(0.05)
    assert threading.active_count() <= before + 1


def test_preflight_probe_oversize_stdout_is_capped_and_fails(tmp_path):
    with pytest.raises(preflight.PreflightError) as err:
        _check(tmp_path, FLOOD)
    assert err.value.code == "ffmpeg.decoder_failed"
    assert isinstance(err.value.__cause__, media_probe_runner.StreamPreparationError)
    assert err.value.__cause__.code == "media.probe_limit"


def test_preflight_probe_normal_output_still_passes(tmp_path):
    assert _check(tmp_path, OK).bytes_rendered > 0
