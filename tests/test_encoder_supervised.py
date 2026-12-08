"""Encoder runs under the supervisor: failed starts recorded, stop reaps the process (#692)."""
import subprocess
import sys

import supervisor
from encoder_supervised import EncoderSupervised


class Owner:
    def __init__(self, ok=True, spawn=False):
        self.ok, self.spawn, self.proc, self.stops = ok, spawn, None, 0

    def start(self):
        if self.spawn:
            self.proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        return self.ok

    def stop(self):
        self.stops += 1

    def adapter(self, **kw):
        return EncoderSupervised(self.start, self.stop, lambda: self.proc, **kw)


def test_false_start_is_a_recorded_failure():
    sup = supervisor.Supervisor()
    sup.add("encoder", Owner(ok=False).adapter())
    assert sup.start("encoder") == supervisor.FAILED
    assert "encoder did not start" in sup._services["encoder"].last_error


def test_healthy_follows_process_and_stop_reaps_even_if_owner_stop_leaves_it():
    owner = Owner(spawn=True)
    sup = supervisor.Supervisor()
    sup.add("encoder", owner.adapter(grace=5), hard=10)
    assert sup.start("encoder") == supervisor.RUNNING
    assert sup.tick() == {"encoder": supervisor.RUNNING}
    proc = owner.proc
    assert sup.stop("encoder") == supervisor.STOPPED
    assert owner.stops == 1 and proc.poll() is not None


def test_dead_encoder_is_unhealthy_and_restarted_after_backoff():
    now = [0.0]
    owner = Owner(spawn=True)
    sup = supervisor.Supervisor(clock=lambda: now[0])
    sup.add("encoder", owner.adapter())
    sup.start("encoder")
    first = owner.proc
    first.kill()
    first.wait()
    assert sup.tick() == {"encoder": supervisor.FAILED}
    now[0] = 5.0
    assert sup.tick() == {"encoder": supervisor.RUNNING}
    assert owner.proc is not first
    sup.stop("encoder")


import os
import signal
import time

import pytest


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PDEATHSIG is Linux-only")
def test_sigkilled_supervisor_does_not_orphan_its_child(tmp_path):
    pidfile = tmp_path / "child.pid"
    code = (
        "import subprocess, sys, time\n"
        "from encoder_supervised import die_with_parent\n"
        "c = subprocess.Popen(['sleep', '60'], preexec_fn=die_with_parent)\n"
        f"open({str(pidfile)!r}, 'w').write(str(c.pid))\n"
        "time.sleep(60)\n")
    src = os.path.dirname(os.path.abspath(__import__("encoder_supervised").__file__))
    sup = subprocess.Popen([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": src})
    try:
        deadline = time.monotonic() + 30  # ceiling only; loops exit as soon as ready
        while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        child = int(pidfile.read_text())
        os.kill(sup.pid, signal.SIGKILL)
        sup.wait(timeout=30)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                state = open(f"/proc/{child}/stat").read().rsplit(")", 1)[1].split()[0]
            except (FileNotFoundError, ProcessLookupError):
                # A reaped PID can surface ESRCH (ProcessLookupError) from
                # /proc/<pid>/stat instead of ENOENT; either way the child is gone.
                state = "gone"
            if state in ("gone", "Z"):
                break
            time.sleep(0.05)
        assert state in ("gone", "Z"), "child survived its SIGKILLed supervisor"
    finally:
        if sup.poll() is None:
            sup.kill()
