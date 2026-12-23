"""#692: a wedged mesh start is bounded, and a late-finishing start never runs unsupervised."""
from __future__ import annotations

import threading
import time

import supervisor
from mesh_supervised import MeshSupervised


class WedgedMesh:
    """start() blocks (e.g. a stalled bind/advertise) and then succeeds."""

    def __init__(self):
        self.gate = threading.Event()
        self.running = False
        self.stops = 0
        self.stopped = threading.Event()

    def start(self):
        self.gate.wait(30)
        self.running = True
        return True

    def healthy(self):
        return self.running

    def stop(self):
        self.running = False
        self.stops += 1
        self.stopped.set()


def test_wedged_mesh_start_is_bounded_and_late_start_is_stopped():
    mesh = WedgedMesh()
    sup = supervisor.Supervisor()
    sup.add("mesh", MeshSupervised(mesh), start_timeout=0.2)
    began = time.monotonic()
    try:
        assert sup.start("mesh") == supervisor.FAILED
        assert time.monotonic() - began < 10.0  # waiting the wedged start out costs 30 s
        assert "timed out" in sup._services["mesh"].last_error
    finally:
        mesh.gate.set()  # the abandoned start completes
    assert mesh.stopped.wait(5), "late mesh start was left running unsupervised"
    assert mesh.running is False and mesh.stops == 1
