"""#692: a wedged encoder that ignores SIGTERM is still killed by a supervised stop."""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

import supervisor
from encoder_supervised import EncoderSupervised

STUBBORN = ("import signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)\n")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGTERM semantics")
def test_stop_all_kills_encoder_that_ignores_sigterm_within_budget():
    box = {}

    def start():
        box["proc"] = subprocess.Popen([sys.executable, "-c", STUBBORN], stdout=subprocess.PIPE)
        assert box["proc"].stdout.readline().strip() == b"ready"  # handler installed

    svc = EncoderSupervised(start, lambda: None, lambda: box.get("proc"), grace=0.3)
    sup = supervisor.Supervisor()
    sup.add("encoder", svc, hard=5.0)
    try:
        assert sup.start("encoder") == "running"
        started = time.monotonic()
        sup.stop_all()
        assert time.monotonic() - started < 4.0
        assert box["proc"].poll() is not None, "encoder survived the supervised stop"
    finally:
        proc = box.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
        if proc is not None:
            proc.stdout.close()
