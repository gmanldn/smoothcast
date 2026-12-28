import threading
import time

import supervisor as sv


class Fake:
    def __init__(self, healthy=True, start_error=None, hang=False):
        self.ok, self.start_error, self.hang = healthy, start_error, hang
        self.starts = self.stops = 0
        self.release = threading.Event()
        self.hang_s = 5.0

    def start(self):
        self.starts += 1
        if self.start_error:
            raise self.start_error

    def healthy(self):
        return self.ok

    def stop(self):
        self.stops += 1
        if self.hang:
            self.release.wait(self.hang_s)


def test_start_and_clean_stop():
    s = sv.Supervisor()
    s.add("portal", Fake())
    assert s.start("portal") == sv.RUNNING
    assert s.stop("portal") == sv.STOPPED


def test_explicit_stop_failure_is_visible_without_restarting_service():
    class FailingStop(Fake):
        def stop(self):
            super().stop()
            if self.stops == 1:
                raise OSError("encoder is still running")

    fake = FailingStop()
    s = sv.Supervisor(backoff_base=0.0)
    s.adopt("encoder", fake)
    assert s.stop_all() == {"encoder": sv.STUCK}
    snapshot = s.snapshot()
    assert snapshot["problems"] == ["encoder"]
    assert snapshot["services"]["encoder"]["last_error"] == "encoder is still running"

    assert s.tick() == {"encoder": sv.STUCK}
    assert s.tick() == {"encoder": sv.STUCK}
    assert (fake.stops, fake.starts) == (1, 0)
    assert s.start("encoder") == sv.STUCK
    assert fake.starts == 0
    assert s.stop("encoder") == sv.STOPPED
    assert s.snapshot()["services"]["encoder"]["last_error"] == ""
    assert s.start("encoder") == sv.RUNNING


def test_inflight_probe_cannot_retire_service_after_explicit_stop_and_start():
    probing = threading.Event()
    release = threading.Event()

    class SlowProbe(Fake):
        def healthy(self):
            probing.set()
            release.wait(2)
            return False

    s = sv.Supervisor()
    fake = SlowProbe()
    s.adopt("encoder", fake, graceful=2)
    tick = threading.Thread(target=s.tick)
    tick.start()
    try:
        assert probing.wait(1)
        assert s.stop("encoder") == sv.STOPPED
        assert s.start("encoder") == sv.RUNNING
    finally:
        release.set()
        tick.join(timeout=3)
    assert not tick.is_alive()
    assert s.states() == {"encoder": sv.RUNNING}
    assert (fake.stops, fake.starts) == (1, 1)


def test_hung_stop_is_abandoned_within_the_hard_deadline():
    fake = Fake(hang=True)
    fake.hang_s = 30.0
    s = sv.Supervisor()
    s.add("portal", fake, hard=0.2)
    s.start("portal")
    began = time.monotonic()
    assert s.stop("portal") == sv.STUCK
    assert time.monotonic() - began < 10.0  # a stop that waits the hang out costs 30 s
    fake.release.set()


def test_unhealthy_service_restarts_after_backoff():
    now = [0.0]
    fake = Fake(healthy=False)
    s = sv.Supervisor(clock=lambda: now[0])
    s.add("mesh", fake)
    s.start("mesh")
    assert s.tick()["mesh"] == sv.FAILED
    assert fake.starts == 1
    assert fake.stops == 1                 # retire the failed instance before retry
    s.tick()
    assert fake.starts == 1            # backoff not elapsed
    now[0] = 5.0
    s.tick()
    assert fake.starts == 2            # restarted


def test_unhealthy_service_that_cannot_stop_is_not_duplicated():
    fake = Fake(healthy=False, hang=True)
    s = sv.Supervisor(backoff_base=0.0, backoff_cap=0.0)
    s.add("portal", fake, hard=0.05)
    assert s.start("portal") == sv.RUNNING
    assert s.tick()["portal"] == sv.STUCK
    assert fake.stops == 1
    s.tick()
    assert fake.starts == 1                 # stuck instance is never started twice
    fake.release.set()


def test_start_failure_is_contained_and_restarts_are_capped():
    now = [0.0]
    fake = Fake(start_error=OSError("port busy"))
    s = sv.Supervisor(clock=lambda: now[0])
    s.add("portal", fake, max_restarts=2)
    assert s.start("portal") == sv.FAILED
    for t in (10, 100, 1000, 10000):
        now[0] = t
        s.tick()
    assert fake.starts == 3            # first start + 2 restarts, then it stops trying


def test_bounded_returns_at_deadline_when_call_hangs():
    import threading
    import time
    import supervisor
    release = threading.Event()
    start = time.monotonic()
    finished, error = supervisor.bounded(release.wait, 0.1)
    assert not finished and error is None and time.monotonic() - start < 1.0
    release.set()


def test_bounded_reports_completion_and_errors():
    import supervisor

    def boom():
        raise OSError("closed")
    assert supervisor.bounded(lambda: None, 1.0) == (True, None)
    finished, error = supervisor.bounded(boom, 1.0)
    assert finished and isinstance(error, OSError)


def test_stop_all_hung_services_share_one_deadline():
    import threading
    import time
    from supervisor import Supervisor, STUCK

    class Hung:
        def start(self): pass
        def healthy(self): return True
        def stop(self): threading.Event().wait(5)

    sup = Supervisor()
    for n in ("a", "b", "c"):
        sup.add(n, Hung(), hard=0.3)
        sup.start(n)
    t0 = time.monotonic()
    states = sup.stop_all()
    assert time.monotonic() - t0 < 0.8
    assert set(states.values()) == {STUCK}


def test_hung_health_probe_cannot_hold_the_tick_and_counts_as_unhealthy():
    class HungProbe(Fake):
        def healthy(self):
            self.release.wait(5)
            return True

    svc = HungProbe()
    s = sv.Supervisor()
    s.add("portal", svc, graceful=0.05, hard=0.5)
    s.start("portal")
    t0 = time.monotonic()
    states = s.tick()
    assert time.monotonic() - t0 < 2
    assert states["portal"] == sv.FAILED
    assert svc.stops == 1
    svc.release.set()


def test_restart_budget_is_restored_after_a_stable_run():
    now = [0.0]
    fake = Fake(healthy=False)
    s = sv.Supervisor(clock=lambda: now[0])
    s.add("mesh", fake, max_restarts=1, stable_after=60.0)
    s.start("mesh")
    s.tick()                       # unhealthy -> FAILED
    now[0] = 5.0
    fake.ok = True
    assert s.tick()["mesh"] == sv.RUNNING and fake.starts == 2   # budget (1) now spent
    now[0] = 30.0
    s.tick()
    assert s._services["mesh"].restarts == 1                     # not yet stable
    now[0] = 70.0
    s.tick()
    assert s._services["mesh"].restarts == 0                     # stable: budget restored
    fake.ok = False
    s.tick()
    now[0] = 80.0
    assert s.tick()["mesh"] == sv.RUNNING and fake.starts == 3   # can restart again


def test_flapping_service_does_not_regain_budget():
    now = [0.0]
    fake = Fake(healthy=False)
    s = sv.Supervisor(clock=lambda: now[0])
    s.add("mesh", fake, max_restarts=2, stable_after=60.0)
    s.start("mesh")
    for t in (1, 5, 20, 60, 100, 200):
        now[0] = float(t)
        s.tick()
    assert fake.starts == 3        # initial + 2 restarts, then given up


def test_stop_still_runs_after_task_runtime_shutdown():
    import task_runtime
    runtime = task_runtime.shared()
    runtime.shutdown(0.5)
    try:
        fake = Fake()
        s = sv.Supervisor()
        s.add("portal", fake)
        s.start("portal")
        assert s.stop("portal") == sv.STOPPED
        assert fake.stops == 1
    finally:
        task_runtime._SHARED = None


def test_hung_stop_after_runtime_shutdown_is_still_bounded():
    import task_runtime
    task_runtime.shared().shutdown(0.5)
    try:
        fake = Fake(hang=True)
        fake.hang_s = 30.0
        s = sv.Supervisor()
        s.add("portal", fake, hard=0.2)
        s.start("portal")
        began = time.monotonic()
        assert s.stop("portal") == sv.STUCK
        assert time.monotonic() - began < 10  # a stop that waits the hang out costs 30 s
        assert fake.stops == 1
        fake.release.set()
    finally:
        task_runtime._SHARED = None


def test_tick_probes_hung_services_concurrently():
    # Oracle: probes overlap (counted in flight), not wall time, which depends on host load.
    fakes = [Fake() for _ in range(4)]
    release = threading.Event()
    lock = threading.Lock()
    in_flight = [0, 0]  # current, peak

    def hung_probe():
        with lock:
            in_flight[0] += 1
            in_flight[1] = max(in_flight[1], in_flight[0])
        try:
            return release.wait(5) and True
        finally:
            with lock:
                in_flight[0] -= 1

    for f in fakes:
        f.healthy = hung_probe
    s = sv.Supervisor()
    for i, f in enumerate(fakes):
        s.add(f"svc{i}", f, graceful=0.3, hard=0.05)
        s.start(f"svc{i}")
    states = s.tick()
    release.set()
    assert in_flight[1] >= 2, "probes ran one after another (peak in flight was 1)"
    assert set(states.values()) <= {sv.FAILED, sv.STUCK}


def test_one_unhealthy_service_does_not_affect_others():
    bad, good = Fake(healthy=False), Fake()
    s = sv.Supervisor(clock=lambda: 0.0)
    s.add("a", bad)
    s.add("b", good)
    s.start("a")
    s.start("b")
    assert s.tick() == {"a": sv.FAILED, "b": sv.RUNNING}


def test_stuck_service_recovers_when_stop_later_succeeds_with_backoff():
    now = [0.0]
    fake = Fake(healthy=False, hang=True)
    s = sv.Supervisor(clock=lambda: now[0])
    s.add("portal", fake, hard=0.05)
    s.start("portal")
    assert s.tick()["portal"] == sv.STUCK
    assert fake.stops == 1
    s.tick()
    assert fake.stops == 1                  # backoff not elapsed: no stop storm
    fake.hang = False                       # the stop path heals
    now[0] = 10.0
    assert s.tick()["portal"] == sv.FAILED  # retired, now eligible for restart
    now[0] = 20.0
    assert s.tick()["portal"] == sv.RUNNING
    assert fake.starts == 2
    fake.release.set()


def test_stuck_retries_are_bounded_and_never_double_start():
    now = [0.0]
    fake = Fake(healthy=False, hang=True)
    s = sv.Supervisor(clock=lambda: now[0], backoff_base=1.0, backoff_cap=1.0)
    s.add("portal", fake, hard=0.01, max_restarts=2)
    s.start("portal")
    for t in range(1, 12):
        now[0] = float(t)
        s.tick()
    assert s.states()["portal"] == sv.STUCK
    assert fake.starts == 1
    assert fake.stops == 3                  # first attempt + max_restarts retries, then visible STUCK
    fake.release.set()


class SlowStart(Fake):
    def __init__(self, fail_late=False):
        super().__init__()
        self.gate = threading.Event()
        self.fail_late = fail_late
        self.running = False
        self.stopped = threading.Event()
        self.start_wait = 5.0

    def start(self):
        self.starts += 1
        self.gate.wait(self.start_wait)
        if self.fail_late:
            raise RuntimeError("late boom")
        self.running = True

    def stop(self):
        self.running = False
        self.stops += 1
        self.stopped.set()


def test_hung_start_is_bounded_and_late_start_is_stopped():
    fake = SlowStart()
    fake.start_wait = 30.0
    s = sv.Supervisor(clock=lambda: 0.0)
    s.add("portal", fake, start_timeout=0.1)
    began = time.monotonic()
    assert s.start("portal") == sv.FAILED
    assert time.monotonic() - began < 10.0  # waiting the slow start out costs 30 s
    assert "timed out" in s._services["portal"].last_error
    fake.gate.set()  # the abandoned start now completes
    assert fake.stopped.wait(2)
    assert fake.running is False and fake.stops == 1
    entry = s._services["portal"]
    deadline = time.monotonic() + 2
    while entry.start_inflight and time.monotonic() < deadline:
        time.sleep(0.01)
    assert entry.late_starts == 1


def test_no_second_start_while_abandoned_start_in_flight():
    now = [0.0]
    fake = SlowStart()
    s = sv.Supervisor(clock=lambda: now[0])
    s.add("portal", fake, start_timeout=0.05)
    s.start("portal")
    now[0] = 100.0
    s.tick()
    assert s.start("portal") == sv.FAILED
    assert fake.starts == 1
    fake.gate.set()
    assert fake.stopped.wait(2)


def test_late_start_that_raises_is_not_stopped():
    fake = SlowStart(fail_late=True)
    s = sv.Supervisor()
    s.add("portal", fake, start_timeout=0.05)
    assert s.start("portal") == sv.FAILED
    fake.gate.set()
    time.sleep(0.2)
    assert fake.stops == 0


def test_fast_start_unaffected_and_unbounded_option():
    s = sv.Supervisor()
    s.add("a", Fake(), start_timeout=1.0)
    s.add("b", Fake(), start_timeout=0)
    assert s.start("a") == sv.RUNNING and s.start("b") == sv.RUNNING
    s.add("c", Fake(start_error=ValueError("x")))
    assert s.start("c") == sv.FAILED


def test_snapshot_reports_stuck_and_exhausted_json_safe():
    import json
    import supervisor_health as sh
    from types import SimpleNamespace as NS
    sup = sv.Supervisor(clock=lambda: 0.0)
    sup.add("ok", NS(start=lambda: None, healthy=lambda: True, stop=lambda: None))
    sup.add("bad", NS(start=lambda: None, healthy=lambda: True, stop=lambda: None), max_restarts=1)
    sup._services["bad"].state, sup._services["bad"].restarts = sv.FAILED, 1
    sup._services["bad"].last_error = "x" * 500
    sup.add("hung", NS(start=lambda: None, healthy=lambda: True, stop=lambda: None))
    sup._services["hung"].state = sv.STUCK
    snap = sup.snapshot()
    json.dumps(snap)
    assert snap["problems"] == ["bad", "hung"]
    assert snap["services"]["bad"]["exhausted"] is True
    assert len(snap["services"]["bad"]["last_error"]) == sh.MAX_ERROR
    assert snap["services"]["ok"] == {"state": "stopped", "last_error": "", "restarts": 0,
                                      "stuck_attempts": 0, "late_starts": 0, "exhausted": False}
    assert snap["services"]["hung"]["exhausted"] is False


def test_snapshot_bounds_service_count_and_stuck_exhaustion():
    import supervisor_health as sh
    from types import SimpleNamespace as NS
    sup = sv.Supervisor()
    for i in range(sh.MAX_SERVICES + 5):
        sup.add(f"s{i}", NS(start=lambda: None, healthy=lambda: True, stop=lambda: None))
    snap = sup.snapshot()
    assert len(snap["services"]) == sh.MAX_SERVICES and snap["truncated"] is True
    e = sup._services["s0"]
    e.state, e.stuck_attempts, e.max_restarts = sv.STUCK, 3, 2
    assert sup.snapshot()["services"]["s0"]["exhausted"] is True


def test_diagnostics_collect_includes_supervisor_and_survives_failure(tmp_path):
    import diagnostics
    from types import SimpleNamespace as NS
    sup = sv.Supervisor()
    sup.add("a", NS(start=lambda: None, healthy=lambda: True, stop=lambda: None))
    out = diagnostics.collect(home=str(tmp_path), supervisor=sup)
    assert out["supervisor"]["services"]["a"]["state"] == "stopped"
    boom = NS(snapshot=lambda: 1 / 0)
    assert diagnostics.collect(home=str(tmp_path), supervisor=boom)["supervisor"] == {"error": "ZeroDivisionError"}


def test_live_supervisors_feed_diagnostics_and_bundle(tmp_path):
    import gc
    import diagnose_bundle
    import diagnostics
    import supervisor_health as sh
    from types import SimpleNamespace as NS
    svc = lambda: NS(start=lambda: None, healthy=lambda: True, stop=lambda: None)  # noqa: E731
    sh._live.clear()
    assert sh.live_snapshot() is None
    assert "supervisor" not in diagnostics.collect(home=str(tmp_path))
    a, b = sv.Supervisor(), sv.Supervisor()
    a.add("mesh", svc())
    b.add("mesh", svc())
    b.add("encoder", svc(), max_restarts=1)
    b._services["encoder"].state, b._services["encoder"].restarts = sv.FAILED, 1
    snap = sh.live_snapshot()
    assert set(snap["services"]) == {"mesh", "1:mesh", "encoder"}
    assert snap["problems"] == ["encoder"]
    assert diagnostics.collect(home=str(tmp_path))["supervisor"]["problems"] == ["encoder"]
    assert diagnose_bundle.collect(tmp_path)["supervisor"]["problems"] == ["encoder"]
    a._services["mesh"].state = sv.STUCK
    assert sh.live_snapshot()["problems"] == ["encoder", "mesh"]
    del a, b
    gc.collect()
    assert sh.live_snapshot() is None
    sh._live.clear()


def test_live_snapshot_survives_failing_supervisor():
    import supervisor_health as sh
    sh._live.clear()
    sup = sv.Supervisor()
    sup.snapshot = lambda: 1 / 0
    assert sh.live_snapshot() == {"services": {}, "problems": [], "truncated": False, "errors": 1}
    sh._live.clear()


def test_tick_not_wedged_by_unbounded_start_and_skips_inflight():
    import threading
    import time
    import supervisor as sv

    gate = threading.Event()

    class Hang:
        def start(self): gate.wait(30)
        def healthy(self): return False
        def stop(self): pass

    s = sv.Supervisor()
    s.add("hang", Hang(), graceful=0.05, hard=0.05, start_timeout=0)
    s._services["hang"].state = sv.FAILED
    t0 = time.monotonic()
    s.tick()
    assert time.monotonic() - t0 < 5
    assert s._services["hang"].tick_inflight
    s.tick()  # straggler still in flight: skipped, not duplicated
    gate.set()
