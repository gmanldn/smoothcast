"""Mesh runs under the supervisor: failed starts are recorded, hangs are bounded (#692)."""
import threading

import supervisor
from mesh_supervised import MeshSupervised


class FakeMesh:
    def __init__(self, ok=True, hang_stop=False):
        self.ok, self.hang_stop = ok, hang_stop
        self.state, self.error = "unavailable", "bind failed"
        self.stopped = threading.Event()
        self.release = threading.Event()

    def start(self):
        return self.ok

    def healthy(self):
        return self.ok

    def stop(self):
        if self.hang_stop:
            self.release.wait(5)
        self.stopped.set()


def test_false_start_is_a_recorded_failure_not_running():
    sup = supervisor.Supervisor()
    sup.add("mesh", MeshSupervised(FakeMesh(ok=False)))
    assert sup.start("mesh") == supervisor.FAILED
    assert "bind failed" in sup._services["mesh"].last_error


def test_healthy_mesh_runs_and_stops_cleanly():
    mesh = FakeMesh()
    sup = supervisor.Supervisor()
    sup.add("mesh", MeshSupervised(mesh))
    assert sup.start("mesh") == supervisor.RUNNING
    assert sup.tick() == {"mesh": supervisor.RUNNING}
    assert sup.stop("mesh") == supervisor.STOPPED and mesh.stopped.is_set()


def test_hung_mesh_stop_is_abandoned_within_hard_deadline():
    mesh = FakeMesh(hang_stop=True)
    sup = supervisor.Supervisor()
    sup.add("mesh", MeshSupervised(mesh), hard=0.2)
    sup.start("mesh")
    assert sup.stop("mesh") == supervisor.STUCK
    mesh.release.set()
