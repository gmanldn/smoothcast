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


def _fake_proc(tmp_path, pid, argv):
    """A private ``/proc`` tree with one process command line for #799."""
    proc = tmp_path / "proc"
    (proc / str(pid)).mkdir(parents=True)
    (proc / str(pid) / "cmdline").write_bytes(b"\0".join(argv) + b"\0")
    return proc


def test_session_encoder_check_rejects_an_unrelated_live_pid(tmp_path):
    # A recycled PID owned by an unrelated process must not pin the idle server.
    (tmp_path / "session.json").write_text('{"ffmpeg_pid": %d}' % os.getpid(), encoding="utf-8")
    proc = _fake_proc(tmp_path, os.getpid(), [b"python3", b"-c", b"pass"])
    assert not server._session_encoder_alive(tmp_path, proc)


def test_session_encoder_check_accepts_this_sessions_encoder(tmp_path):
    (tmp_path / "session.json").write_text('{"ffmpeg_pid": %d}' % os.getpid(), encoding="utf-8")
    playlist = f"{tmp_path}/movie-{'a' * 32}.m3u8".encode()
    proc = _fake_proc(tmp_path, os.getpid(), [b"ffmpeg", b"-y", playlist])
    assert server._session_encoder_alive(tmp_path, proc)


def test_idle_exit_due_waits_while_the_session_encoder_is_alive(monkeypatch):
    monkeypatch.setattr(server, "_orphaned", lambda pid, proc=server.Path("/proc"): True)
    monkeypatch.setattr(server, "_session_encoder_alive",
                        lambda root, proc=server.Path("/proc"): True)
    assert not server._idle_exit_due(stopped=False)


def test_idle_exit_due_leaves_a_genuinely_abandoned_server(monkeypatch):
    monkeypatch.setattr(server, "_orphaned", lambda pid, proc=server.Path("/proc"): True)
    monkeypatch.setattr(server, "_session_encoder_alive",
                        lambda root, proc=server.Path("/proc"): False)
    assert server._idle_exit_due(stopped=False)


def test_idle_exit_due_keeps_a_server_whose_app_is_alive(monkeypatch):
    monkeypatch.setattr(server, "_orphaned", lambda pid, proc=server.Path("/proc"): False)
    monkeypatch.setattr(server, "_session_encoder_alive",
                        lambda root, proc=server.Path("/proc"): False)
    assert not server._idle_exit_due(stopped=False)


def test_out_of_range_saved_pid_is_not_alive_and_does_not_kill_the_watchdog(tmp_path):
    # A corrupt session.json ffmpeg_pid must read as "not running", not raise
    # OverflowError out of the idle watchdog thread.
    assert not pid_probe.alive(2 ** 70)
    (tmp_path / "session.json").write_text('{"ffmpeg_pid": %d}' % 2 ** 70, encoding="utf-8")
    assert not server._session_encoder_alive(tmp_path)


def test_non_finite_saved_pid_means_no_encoder_not_a_watchdog_crash(tmp_path):
    for text in ('{"ffmpeg_pid": 1e999}', '{"ffmpeg_pid": Infinity}', '{"ffmpeg_pid": NaN}'):
        (tmp_path / "session.json").write_text(text, encoding="utf-8")
        assert server._session_encoder_alive(tmp_path) is False
