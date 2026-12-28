"""The monitor keeps a bounded tail of its analyser's stderr so a silent failure can be explained."""
import subprocess
import sys
import time

import audio_monitor
from audio_monitor import AudioMonitor

NOISY = ("import sys\n"
         "for i in range(500):\n"
         "    sys.stderr.write('line %d\\n' % i)\n"
         "sys.stderr.write('final failure reason\\n')\n")


def _run_fake_analyser(monkeypatch, tmp_path):
    real = subprocess.Popen

    def fake(args, **kw):
        return real([sys.executable, "-c", NOISY], **kw)

    monkeypatch.setattr(audio_monitor.subprocess, "Popen", fake)
    monitor = AudioMonitor()
    monitor.start(tmp_path / "x.wav", [])
    deadline = time.monotonic() + 20
    while monitor._proc is not None and monitor._proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    return monitor


def test_stderr_tail_is_bounded_and_survives_stop(monkeypatch, tmp_path):
    monitor = _run_fake_analyser(monkeypatch, tmp_path)
    live = monitor.stderr_tail()
    monitor.stop()
    after = monitor.stderr_tail()
    assert "final failure reason" in live
    assert after == live or "final failure reason" in after
    assert len(after.splitlines()) <= audio_monitor._STDERR_TAIL_LINES
    assert "line 0" not in after  # the head is dropped; only a tail is kept


def test_a_fresh_start_clears_the_previous_tail(monkeypatch, tmp_path):
    monitor = _run_fake_analyser(monkeypatch, tmp_path)
    monitor.stop()
    assert monitor.stderr_tail()
    monkeypatch.undo()
    monitor.start(tmp_path / "missing-binary.wav", ["anull"])
    monitor.stop()
    assert "final failure reason" not in monitor.stderr_tail()
