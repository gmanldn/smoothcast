"""A hung portal service never interrupts an active cast (#692)."""
import subprocess
import sys
import threading
import time

import portal_service
import supervisor
from encoder_supervised import EncoderSupervised


class HungPortal:
    def __init__(self, release):
        self.release = release
        self.thread = type("T", (), {"is_alive": lambda s: True})()

    def stop(self):
        self.release.wait(10)


def _cast_supervisor(release, now):
    """Encoder (the active cast) and a portal whose stop and probe hang."""
    box = {}

    def start():
        box["proc"] = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    enc = EncoderSupervised(start, lambda: None, lambda: box.get("proc"))
    portal = portal_service.PortalService(lambda: HungPortal(release))
    portal.healthy = lambda: release.wait(10) and False  # probe hangs, then fails
    sup = supervisor.Supervisor(clock=lambda: now[0])
    sup.add("encoder", enc, graceful=5, hard=10)
    sup.add("portal", portal, graceful=0.1, hard=0.2)
    return sup, box


def test_hung_portal_probe_and_stop_leave_the_running_cast_untouched():
    release, now = threading.Event(), [0.0]
    sup, box = _cast_supervisor(release, now)
    try:
        sup.start("encoder")
        sup.start("portal")
        cast = box["proc"]
        began = time.monotonic()
        states = sup.tick()
        assert time.monotonic() - began < 3  # probe + stop bounded, tick not held
        assert states == {"encoder": supervisor.RUNNING, "portal": supervisor.STUCK}
        assert cast.poll() is None  # cast still playing
        assert sup.tick()["encoder"] == supervisor.RUNNING  # later ticks too
        assert cast.poll() is None
    finally:
        release.set()
        sup.stop_all()
        proc = box.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()


def test_crashed_portal_restarts_while_cast_keeps_running():
    now, release = [0.0], threading.Event()
    box = {}

    def start():
        box["proc"] = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    enc = EncoderSupervised(start, lambda: None, lambda: box.get("proc"))
    portals = []

    def make():
        portals.append(HungPortal(release))
        portals[-1].stop = lambda: None
        return portals[-1]

    svc = portal_service.PortalService(make)
    sup = supervisor.Supervisor(clock=lambda: now[0])
    sup.add("encoder", enc)
    sup.add("portal", svc)
    try:
        sup.start("encoder")
        sup.start("portal")
        cast = box["proc"]
        portals[0].thread = type("T", (), {"is_alive": lambda s: False})()  # crash
        assert sup.tick()["portal"] == supervisor.FAILED
        now[0] = 5.0
        assert sup.tick() == {"encoder": supervisor.RUNNING, "portal": supervisor.RUNNING}
        assert len(portals) == 2 and cast.poll() is None
    finally:
        sup.stop_all()
        proc = box.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
