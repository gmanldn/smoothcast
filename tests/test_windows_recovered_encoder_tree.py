"""#9020: a recovered encoder on Windows is stopped together with what it launched.

Linux stands in for Windows by setting ``sys.platform``. The processes are real and
belong to the test; the shell plays Chocolatey's ffmpeg shim and ``sleep`` the encoder.
This proves the ordering and the identity fences, not Windows process behaviour.
"""
from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

import process_identity as identity
import streamer

psutil = pytest.importorskip("psutil")
SHELL = shutil.which("sh")
pytestmark = pytest.mark.skipif(sys.platform == "win32" or SHELL is None, reason="needs a POSIX shell")


@pytest.fixture
def launcher(monkeypatch):
    """A recovered ``ffmpeg`` launcher and the process it started."""
    monkeypatch.setattr(identity, "psutil", psutil)
    monkeypatch.setattr(streamer, "_note_termination", lambda *args: None)
    leader = subprocess.Popen(
        ["ffmpeg", "-c", "sleep 60 & echo $!; wait", "ffmpeg", "-progress", str(streamer.PROGRESS_FILE)],
        executable=SHELL, stdout=subprocess.PIPE, text=True)
    child = psutil.Process(int(leader.stdout.readline()))
    try:
        yield leader, child
    finally:
        for process in (child, leader):
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        leader.wait(5)
        leader.stdout.close()


def _handle(leader):
    return streamer.PidHandle(leader.pid, "encoder", psutil.Process(leader.pid).create_time())


def _ended(process) -> bool:
    """Gone, or dead and waiting for this machine's init to collect it."""
    try:
        process.wait(3)
    except psutil.TimeoutExpired:
        return process.status() == psutil.STATUS_ZOMBIE
    return True


def test_on_windows_the_real_encoder_ends_with_its_launcher(launcher, monkeypatch):
    leader, child = launcher
    monkeypatch.setattr(identity.sys, "platform", "win32")
    handle = _handle(leader)
    assert handle.poll() is None
    handle.terminate()
    leader.wait(5)
    assert _ended(child)


def test_a_reused_pid_ends_neither_process(launcher, monkeypatch):
    leader, child = launcher
    monkeypatch.setattr(identity.sys, "platform", "win32")
    streamer.PidHandle(leader.pid, "encoder", psutil.Process(leader.pid).create_time() - 30).terminate()
    assert leader.poll() is None and child.is_running()


def test_children_are_left_alone_when_the_launcher_is_not_signalled(launcher, monkeypatch):
    leader, child = launcher
    monkeypatch.setattr(identity.sys, "platform", "win32")
    monkeypatch.setattr(identity, "signal_verified", lambda *args, **kwargs: False)
    _handle(leader).terminate()
    assert leader.poll() is None and child.is_running()


def test_another_accounts_child_is_never_ended(launcher, monkeypatch):
    leader, child = launcher
    monkeypatch.setattr(identity.sys, "platform", "win32")
    real = psutil.Process.username
    monkeypatch.setattr(psutil.Process, "username",
                        lambda self: "someone-else" if self.pid == child.pid else real(self))
    _handle(leader).terminate()
    leader.wait(5)
    assert child.is_running() and child.status() != psutil.STATUS_ZOMBIE


def test_other_systems_still_signal_only_the_verified_process(launcher):
    leader, child = launcher
    _handle(leader).terminate()
    leader.wait(5)
    assert child.is_running() and child.status() != psutil.STATUS_ZOMBIE
