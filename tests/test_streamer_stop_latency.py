"""Ending a cast stops encoder and server together (fake children, no ffmpeg)."""
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import streamer

_SLOW = (
    "import signal, sys, time\n"
    "signal.signal(signal.SIGTERM, lambda *a: (time.sleep(0.5), sys.exit(0)))\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)\n"
)
_STUBBORN = (
    "import signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)\n"
)


def _child(code):
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                            text=True, start_new_session=True)
    assert proc.stdout.readline().strip() == "ready"
    return proc


def _quiet_session(monkeypatch, tmp_path):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", lambda: None)
    session = streamer.Session()
    session._stop_sampler = lambda: None
    return session


def test_stop_overlaps_encoder_and_server_shutdown(monkeypatch, tmp_path):
    session = _quiet_session(monkeypatch, tmp_path)
    session.ffmpeg, session.server = _child(_SLOW), _child(_SLOW)
    children = (session.ffmpeg, session.server)
    started = time.monotonic()
    session.stop("dev", send_stop=False)
    elapsed = time.monotonic() - started
    assert all(child.poll() is not None for child in children)
    assert elapsed < 0.85, f"serial shutdown took {elapsed:.2f}s"


def test_stop_still_kills_and_reaps_a_child_that_ignores_the_signal(monkeypatch, tmp_path):
    session = _quiet_session(monkeypatch, tmp_path)
    stubborn, polite = _child(_STUBBORN), _child(_SLOW)
    session.ffmpeg, session.server = stubborn, polite
    session.stop("dev", send_stop=False)
    assert stubborn.poll() is not None and polite.poll() is not None
