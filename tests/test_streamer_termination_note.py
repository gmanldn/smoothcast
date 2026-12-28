"""#7480: every stop signal names its caller in server.log."""
import signal
import subprocess
import sys

import streamer


def _log_lines(tmp_path):
    path = tmp_path / "server.log"
    return path.read_text().splitlines() if path.exists() else []


def test_terminate_pid_notes_role_pid_and_caller(tmp_path, monkeypatch):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer.process_identity, "stop_verified", lambda *a, **k: None)
    streamer._terminate_pid(4242, "server")
    lines = [x for x in _log_lines(tmp_path) if "terminating" in x]
    assert len(lines) == 1
    assert "server pid=4242" in lines[0]
    assert "test_terminate_pid_notes_role_pid_and_caller" in lines[0]


def test_sigterm_to_child_is_noted_but_sigkill_is_not(tmp_path, monkeypatch):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        streamer._signal_group_or_proc(proc, signal.SIGTERM)
        proc.wait(timeout=10)
    finally:
        proc.kill()
    lines = [x for x in _log_lines(tmp_path) if "terminating child" in x]
    assert len(lines) == 1 and f"pid={proc.pid}" in lines[0]


def test_note_has_no_paths_and_logging_failure_is_swallowed(tmp_path, monkeypatch):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    streamer._note_termination("server", 1)
    text = "\n".join(_log_lines(tmp_path))
    assert str(tmp_path) not in text and "/" not in text.split("terminating", 1)[1]

    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(streamer.error_log, "ErrorLog", boom)
    streamer._note_termination("server", 1)  # must not raise
