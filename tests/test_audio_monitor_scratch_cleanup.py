"""A monitor that cannot start must not leave its scratch folder behind (#6272)."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import audio_monitor  # noqa: E402


def _scratch(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("cast-mon-"))


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    return audio_monitor.AudioMonitor()


def test_missing_media_tool_leaves_no_scratch(monitor, tmp_path, monkeypatch):
    def missing(name):
        raise RuntimeError("ffmpeg is not installed")

    monkeypatch.setattr(audio_monitor.media_tools, "resolve_media_tool", missing)
    with pytest.raises(RuntimeError):
        monitor.start("/m/a.mp4", [])
    assert _scratch(tmp_path) == []
    assert monitor._dir is None


def test_path_the_os_refuses_leaves_no_scratch_and_does_not_raise(monitor, tmp_path):
    monitor.start("/m/a\0b.mp4", [])
    assert _scratch(tmp_path) == []
    assert monitor._proc is None


def test_popen_failure_still_cleans_up(monitor, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError(2, "no such file")

    monkeypatch.setattr(audio_monitor.subprocess, "Popen", boom)
    monitor.start("/m/a.mp4", [])
    assert _scratch(tmp_path) == []
    assert os.path.isdir(tmp_path)
