"""Fault injection: no orphan encoder process after supervised failures (#692).

A sleeping Python child stands in for ffmpeg; real processes, no real ffmpeg.
"""
import subprocess
import sys
import threading

import supervisor
from encoder_supervised import EncoderSupervised


def _spawn():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def _service(owner_stop, grace=5):
    box = {}

    def start():
        box["proc"] = _spawn()

    svc = EncoderSupervised(start, owner_stop, lambda: box.get("proc"), grace=grace)
    return svc, box


def _cleanup(box):
    proc = box.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()
        proc.wait()


def test_owner_stop_raising_still_reaps_the_child_on_stop_all():
    def bad_stop():
        raise RuntimeError("owner stop blew up")

    svc, box = _service(bad_stop)
    sup = supervisor.Supervisor()
    sup.add("encoder", svc, hard=10)
    try:
        assert sup.start("encoder") == supervisor.RUNNING
        sup.stop_all()
        assert box["proc"].poll() is not None
    finally:
        _cleanup(box)


def test_hung_owner_stop_is_abandoned_then_child_is_reaped_when_it_unblocks():
    release = threading.Event()
    svc, box = _service(lambda: release.wait(10))
    sup = supervisor.Supervisor()
    sup.add("encoder", svc, hard=0.2)
    try:
        sup.start("encoder")
        assert sup.stop("encoder") == supervisor.STUCK
        release.set()
        assert box["proc"].wait(timeout=10) is not None
    finally:
        release.set()
        _cleanup(box)


def test_unhealthy_restart_does_not_leave_the_previous_child_running():
    now = [0.0]
    box = {}
    spawned = []

    def start():
        box["proc"] = _spawn()
        spawned.append(box["proc"])

    svc = EncoderSupervised(start, lambda: None, lambda: box.get("proc"), grace=5)
    sup = supervisor.Supervisor(clock=lambda: now[0])
    sup.add("encoder", svc)
    try:
        sup.start("encoder")
        # Health fails while the process is alive (e.g. stalled encoder).
        svc.healthy = lambda: False
        assert sup.tick() == {"encoder": supervisor.FAILED}
        assert spawned[0].poll() is not None  # retired before any restart
        now[0] = 5.0
        del svc.healthy
        assert sup.tick() == {"encoder": supervisor.RUNNING}
        assert len(spawned) == 2 and spawned[1].poll() is None
        sup.stop_all()
        assert all(p.poll() is not None for p in spawned)
    finally:
        for p in spawned:
            if p.poll() is None:
                p.kill()
                p.wait()
