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
