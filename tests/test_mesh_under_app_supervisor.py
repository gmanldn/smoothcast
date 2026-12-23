"""A real MeshService under AppSupervision survives injected faults (#692 fault injection)."""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import app_supervisor
import mesh_service as svc
import mesh_supervised
import supervisor as sv
import task_runtime


class NoRuntime:
    def scope(self):
        return task_runtime.Scope()

    def spawn_daemon(self, *a, **k):
        return None


def _mesh(tmp_path):
    cfg = svc.MeshConfig(bind_ip="127.0.0.1", name="fi", version="1.2.0", enabled=True,
                         multicast=False, beacon_port=0, state_dir=tmp_path / "fi")
    return svc.MeshService(cfg)


def _threads():
    return {t for t in threading.enumerate() if t.name.startswith("smoothcast-mesh")}


def _app(mesh):
    app = app_supervisor.AppSupervision(runtime=NoRuntime)
    assert mesh.start()
    app.adopt("mesh", mesh_supervised.MeshSupervised(mesh))
    return app


def test_healthy_real_mesh_shuts_down_cleanly_through_supervisor(tmp_path):
    before = _threads()
    mesh = _mesh(tmp_path)
    app = _app(mesh)
    assert app.tick() == {"mesh": sv.RUNNING}
    assert app.shutdown() == {"mesh": sv.STOPPED}
    assert mesh.state == "stopped"
    deadline = time.monotonic() + 10
    while _threads() - before and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not (_threads() - before)


def test_hung_mesh_component_cannot_block_shutdown_past_budget(tmp_path):
    mesh = _mesh(tmp_path)
    app = _app(mesh)
    gate = threading.Event()
    mesh.publisher.close = lambda: gate.wait(20)   # a wedged close step on the mesh loop
    entry = app.supervisor._services["mesh"]
    budget = entry.hard
    t0 = time.monotonic()
    try:
        states = app.shutdown()
        elapsed = time.monotonic() - t0
    finally:
        gate.set()
    assert states == {"mesh": sv.STUCK}
    assert elapsed < budget + 2.0
    mesh.stop()


def test_wedged_mesh_loop_is_retired_and_reported_failed(tmp_path):
    mesh = _mesh(tmp_path)
    app = _app(mesh)
    gate = threading.Event()
    threading.Timer(1.5, gate.set).start()          # the wedge clears while the supervisor retires it
    try:
        mesh._loop.call_later(0.0, lambda: gate.wait(20))   # block the loop thread itself
        time.sleep(0.2)
        mesh._loop._last_progress = time.monotonic() - 3600
        assert not mesh.healthy()
        assert app.tick() == {"mesh": sv.FAILED}
        assert mesh.state == "stopped"
    finally:
        gate.set()
        app.shutdown()
