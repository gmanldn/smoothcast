"""Bounded off-foreground activity recorder: queue caps, drain and loss (#822)."""
from __future__ import annotations

import activity_recorder


def test_drain_persists_every_queued_event_in_order():
    seen = []
    recorder = activity_recorder.ActivityRecorder(
        lambda kind, details: seen.append((kind, details)))
    assert recorder.record("cast_start")
    assert recorder.record("cast_stop", {"reason": "user"})
    assert recorder.drain() == 2
    assert seen == [("cast_start", {}), ("cast_stop", {"reason": "user"})]
    assert recorder.pending() == 0


def test_a_full_queue_drops_and_counts_instead_of_growing():
    recorder = activity_recorder.ActivityRecorder(lambda *_: None, capacity=2)
    assert recorder.record("a") and recorder.record("b")
    assert not recorder.record("c")
    assert recorder.dropped == 1 and recorder.pending() == 2


def test_a_sink_failure_is_dropped_and_counted_not_raised():
    def sink(kind, details):
        raise OSError("locked")

    recorder = activity_recorder.ActivityRecorder(sink)
    recorder.record("a")
    assert recorder.drain() == 0
    assert recorder.dropped == 1 and recorder.pending() == 0


def test_start_uses_the_runtime_daemon_not_a_raw_thread():
    started = {}

    class FakeRuntime:
        def scope(self):
            return "scope"

        def spawn_daemon(self, name, scope, fn):
            started["name"], started["scope"], started["fn"] = name, scope, fn

    recorder = activity_recorder.start(lambda *_: None, runtime=FakeRuntime())
    assert started["name"] == "activity-recorder" and started["scope"] == "scope"
    assert recorder.pending() == 0


def test_failing_after_drain_is_logged_with_a_code_not_swallowed(monkeypatch):
    import error_log
    logged = []
    monkeypatch.setattr(error_log, "log",
                        lambda msg, **kw: logged.append((msg, kw.get("code"))))

    class Runtime:
        def scope(self):
            class Scope:
                def wait(self, _interval):
                    return True
            return Scope()

        def spawn_daemon(self, _name, scope, fn):
            fn(scope)

    def boom():
        raise RuntimeError("sampler broke")

    activity_recorder.start(lambda *_: None, runtime=Runtime(), after_drain=boom)
    assert logged == [("Activity telemetry sample failed", "ui.telemetry_sample_failed")]
