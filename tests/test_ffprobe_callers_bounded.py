"""Remaining ffprobe callers run through the bounded runner (#8238)."""
from __future__ import annotations

import sys
from unittest import mock

import library_index
import library_index_v2
import media_probe_runner
import media_tools
import screenshot

REAL = media_probe_runner._ffprobe_cancellable
HANG = "import time; time.sleep(30)"
FLOOD = "import sys; sys.stdout.write('x' * 5_000_000)"


def _runner(code: str):
    def run(args, cancel, **kwargs):
        return REAL([sys.executable, "-c", code], cancel, **kwargs)
    return run


def _patched(code: str):
    return mock.patch.object(media_probe_runner, "_ffprobe_cancellable", side_effect=_runner(code))


def _which():
    return mock.patch.object(media_tools.shutil, "which", return_value="/usr/bin/ffprobe")


def test_library_index_probe_bounds(tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")
    with _which(), _patched(FLOOD):
        meta, ok = library_index._probe(f)
    assert not ok and "output limit" in meta["probe_error"]
    with _which(), mock.patch.object(
            media_probe_runner, "_ffprobe_cancellable",
            side_effect=lambda a, c, **k: REAL([sys.executable, "-c", HANG], c, timeout=0.3)):
        meta, ok = library_index._probe(f)
    assert not ok and meta["probe_error"]


def test_library_index_v2_probe_bounds(tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")
    with _which(), _patched(FLOOD):
        assert library_index_v2.probe_tags(f) == {}
    with _which(), mock.patch.object(
            media_probe_runner, "_ffprobe_cancellable",
            side_effect=lambda a, c, **k: REAL([sys.executable, "-c", HANG], c, timeout=0.3)):
        assert library_index_v2.probe_tags(f) == {}


def test_screenshot_embedded_art_probe_bounds(tmp_path):
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x")
    with _patched(FLOOD):
        try:
            screenshot.cover_art(f)
        except screenshot.CaptureError:
            pass
        else:
            raise AssertionError("oversize probe output must be refused")
