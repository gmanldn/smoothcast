import os
import subprocess
import sys

import pid_probe
import server


def test_own_pid_is_alive_and_junk_is_not():
    assert pid_probe.alive(os.getpid())
    assert not pid_probe.alive(None) and not pid_probe.alive(0) and not pid_probe.alive(-5)


def test_exited_child_is_not_alive():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert not pid_probe.alive(child.pid)


def test_server_encoder_check_does_not_read_proc(tmp_path, monkeypatch):
    (tmp_path / "session.json").write_text('{"ffmpeg_pid": %d}' % os.getpid(), encoding="utf-8")
    monkeypatch.setattr(server.Path, "exists", lambda self: False)  # a Windows host has no /proc
    assert server._session_encoder_alive(tmp_path)
