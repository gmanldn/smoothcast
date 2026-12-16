"""Regression for native fixture setup failures contaminating unrelated tests."""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

import castctl
import streamer
from fake_receivers import FakeCast
import test_session_engine_characterisation as engine


def test_fake_cast_explicit_python_launch_and_cleanup(tmp_path):
    original = castctl.CATT
    command = castctl.frozen_runtime.catt_command
    with FakeCast(tmp_path) as fake:
        fake.add_device("Test only")
        argv = castctl.catt_command(["scan", "-j"])
        assert argv[:2] == [sys.executable, str(fake.script)]
        result = subprocess.run(argv, capture_output=True, text=True, check=True, timeout=10)
        assert "Test only" in result.stdout
        assert fake.calls("scan") == [["scan", "-j"]]
    assert castctl.CATT == original
    assert castctl.frozen_runtime.catt_command is command


@pytest.mark.parametrize("stage", ["construct", "add_device"])
def test_session_fixture_restores_globals_if_setup_fails(tmp_path, monkeypatch, stage):
    # Register the original values in pytest's undo stack too, so a red
    # regression on the old fixture cannot poison the rest of the worker.
    originals = [(subprocess, "Popen"), (time, "sleep"), (streamer, "ffprobe"),
                 (streamer, "require_compatible_ffmpeg"), (engine.cast_session, "Async"),
                 (engine.cast_path, "Async"), (engine.cast_session, "save_config"),
                 (engine.cast_path, "CONFIG_DIR"), (engine.install_store, "record_event"),
                 (engine.hdr_tonemap, "require_available"), (streamer, "_save_session"),
                 (streamer, "clear_session"), (streamer, "load_session"),
                 (castctl, "CATT"), (castctl.frozen_runtime, "catt_command")]
    saved = [(owner, attr, getattr(owner, attr)) for owner, attr in originals]
    for owner, attr, value in saved:
        monkeypatch.setattr(owner, attr, value)

    def fail(*_args, **_kw):
        raise RuntimeError("injected fixture setup failure")

    if stage == "construct":
        monkeypatch.setattr(engine, "FakeCast", fail)
    else:
        monkeypatch.setattr(FakeCast, "add_device", fail)
    original_catt = castctl.CATT
    original_command = castctl.frozen_runtime.catt_command
    fixture = engine.rig.__wrapped__(tmp_path)
    with pytest.raises(RuntimeError, match="injected fixture setup failure"):
        next(fixture)
    for owner, attr, value in saved:
        assert getattr(owner, attr) is value, attr
    assert castctl.CATT == original_catt
    assert castctl.frozen_runtime.catt_command is original_command
