"""The active transcode encoder is visible to app diagnostics (#2901)."""
from types import SimpleNamespace

import app_supervisor
import cast_session
import supervisor as sv
import supervisor_health
import task_runtime


class NoRuntime:
    def scope(self):
        return task_runtime.Scope()

    def spawn_daemon(self, *args, **kwargs):
        return None


class Process:
    def __init__(self):
        self.running = True
        self.terminated = 0

    def poll(self):
        return None if self.running else 0

    def terminate(self):
        self.terminated += 1
        self.running = False

    def wait(self, timeout=None):
        return 0


def test_failed_encoder_is_reported_and_released_with_its_session():
    owner = SimpleNamespace(_supervised_encoder_session=None)
    app = app_supervisor.of(
        owner, runtime=NoRuntime,
        supervisor=sv.Supervisor(backoff_base=0.0, backoff_cap=0.0),
    )
    process = Process()
    session = SimpleNamespace(mode="transcode", ffmpeg=process)

    cast_session.SessionMixin._sync_encoder_supervision(owner, session)
    assert app.supervisor.states() == {"encoder": sv.RUNNING}
    process.running = False
    assert app.tick() == {"encoder": sv.FAILED}
    assert process.terminated == 0  # already exited; no extra process is spawned
    health = supervisor_health.snapshot(app.supervisor._services)
    assert health["services"]["encoder"]["state"] == "failed"

    cast_session.SessionMixin._sync_encoder_supervision(owner, None)
    assert app.tick() == {}
    assert app.supervisor.states() == {}
    app.shutdown()
