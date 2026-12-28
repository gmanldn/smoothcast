import threading
import time

import pytest

import task_runtime as tr
from ui_dispatcher import CoalescingDispatcher


def test_result_is_delivered_through_the_dispatcher():
    got, dispatched = [], []
    rt = tr.Runtime(deliver=lambda fn: (dispatched.append(1), fn()))
    scope = rt.scope()
    rt.submit("network", scope, lambda s: 42, lambda r, e: got.append((r, e))).result(2)
    assert got == [(42, None)] and dispatched
    rt.shutdown()


def test_future_can_expose_non_ui_work_result():
    rt = tr.Runtime()
    try:
        future = rt.submit("network", rt.scope(), lambda _scope: 42)
        assert future.result(2) == 42
    finally:
        rt.shutdown()


def test_shutdown_names_the_overdue_pool_work_and_thread():
    """#1859: a shutdown budget miss must identify what was still running."""
    release = threading.Event()
    rt = tr.Runtime()
    try:
        rt.submit("disk", rt.scope(), lambda _scope: release.wait(5))
        rt.spawn_daemon("stuck-cleanup", rt.scope(), lambda _scope: release.wait(5),
                        thread_name="smoothcast-stuck-cleanup")
        time.sleep(0.15)                       # let both really start
        assert rt.shutdown(budget=0.05) is False
        assert "pool:disk" in rt.last_shutdown_overdue
        assert "thread:smoothcast-stuck-cleanup" in rt.last_shutdown_overdue
    finally:
        release.set()                          # never leak a blocked worker


def test_overdue_shutdown_is_named_in_the_error_log(monkeypatch):
    logged: list[str] = []
    import error_log

    codes: list[str | None] = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: (logged.append(message), codes.append(kw.get("code"))))
    release = threading.Event()
    rt = tr.Runtime()
    try:
        rt.submit("cpu", rt.scope(), lambda _scope: release.wait(5))
        time.sleep(0.15)
        assert rt.shutdown(budget=0.05) is False
        assert codes == ["runtime.shutdown_budget_missed"]
        assert any("Task runtime shutdown budget missed" in line and "pool:cpu" in line
                   for line in logged), logged
    finally:
        release.set()


def test_clean_shutdown_names_nothing(monkeypatch):
    logged: list[str] = []
    import error_log

    monkeypatch.setattr(error_log, "log", lambda message, **_kwargs: logged.append(message))
    rt = tr.Runtime()
    assert rt.submit("disk", rt.scope(), lambda _scope: 1).result(2) == 1
    assert rt.shutdown(budget=0.5) is True
    assert rt.last_shutdown_overdue == ()
    assert logged == []


def test_completed_work_releases_its_label():
    rt = tr.Runtime()
    future = rt.submit("cpu", rt.scope(), lambda _scope: 1)
    assert future.result(2) == 1
    deadline = time.monotonic() + 2
    while rt._future_labels and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rt._future_labels == {}
    assert rt.shutdown(budget=0.5) is True


def test_configure_updates_an_existing_runtime_dispatcher(monkeypatch):
    callbacks, got = [], []
    rt = tr.Runtime()
    monkeypatch.setattr(tr, "_SHARED", rt)
    assert tr.configure(callbacks.append) is rt
    future = rt.submit("network", rt.scope(), lambda _scope: 7,
                       lambda result, _error: got.append(result))
    assert future is not None
    future.result(2)
    assert got == [] and len(callbacks) == 1
    callbacks.pop()()
    assert got == [7]
    rt.shutdown()


def test_coalescing_dispatcher_batches_callbacks_and_respects_batch_limit():
    scheduled, seen = [], []
    dispatcher = CoalescingDispatcher(scheduled.append, batch_size=2)
    for value in range(5):
        dispatcher(lambda value=value: seen.append(value))
    assert len(scheduled) == 1
    assert scheduled.pop(0)() is False
    assert seen == [0, 1] and len(scheduled) == 1
    assert scheduled.pop(0)() is False
    assert seen == [0, 1, 2, 3] and len(scheduled) == 1
    assert scheduled.pop(0)() is False
    assert seen == [0, 1, 2, 3, 4] and not scheduled


def test_coalescing_dispatcher_discards_callbacks_after_shutdown():
    scheduled, seen = [], []
    dispatcher = CoalescingDispatcher(scheduled.append)
    dispatcher(lambda: seen.append("pending"))
    dispatcher.shutdown()
    scheduled.pop(0)()
    dispatcher(lambda: seen.append("late"))
    assert seen == [] and not scheduled


def test_coalescing_dispatcher_keeps_draining_after_a_callback_error():
    scheduled, seen = [], []
    dispatcher = CoalescingDispatcher(scheduled.append)

    def fail():
        raise ValueError("bad UI callback")

    dispatcher(fail)
    dispatcher(lambda: seen.append("still delivered"))
    scheduled.pop()()
    assert seen == ["still delivered"]
    assert list(dispatcher.errors) == [("ui-callback", "ValueError")]


def test_errors_reach_the_owner_not_the_void():
    got = []
    rt = tr.Runtime()
    rt.submit("disk", rt.scope(), lambda s: 1 / 0, lambda r, e: got.append(e)).result(2)
    assert isinstance(got[0], ZeroDivisionError)
    rt.shutdown()


def test_concurrency_is_bounded_per_class():
    rt = tr.Runtime(limits={"network": 2})
    live, peak, lock = [0], [0], threading.Lock()

    def work(_s):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.05)
        with lock:
            live[0] -= 1
    scope = rt.scope()
    for f in [rt.submit("network", scope, work) for _ in range(8)]:
        f.result(5)
    assert peak[0] <= 2
    rt.shutdown()


def test_reserved_network_probe_lane_is_independent_of_regular_network_load():
    rt = tr.Runtime(limits={"network": 1, "network_probe": 1})
    release = threading.Event()
    probe_started = threading.Event()
    try:
        rt.submit("network", rt.scope(), lambda _scope: release.wait(2))
        probe = rt.submit("network_probe", rt.scope(), lambda _scope: probe_started.set())
        assert probe is not None and probe.result(1) is None
        assert probe_started.is_set()
    finally:
        release.set()
        rt.shutdown()


def test_stress_slow_tasks_bound_threads_and_leave_no_workers():
    rt = tr.Runtime(limits={"network": 2})
    release = threading.Event()
    started = threading.Event()
    live, peak, lock, worker_ids = [0], [0], threading.Lock(), set()

    def work(_scope):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
            worker_ids.add(threading.get_ident())
            if live[0] == 2:
                started.set()
        release.wait(3)
        with lock:
            live[0] -= 1

    try:
        futures = [rt.submit("network", rt.scope(), work) for _ in range(100)]
        assert all(future is not None for future in futures)
        assert started.wait(2)
        assert len(worker_ids) <= 2
        release.set()
        assert all(future.result(5) is None for future in futures)
        assert peak[0] <= 2
        assert rt.shutdown(budget=1.0)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and any(
                thread.ident in worker_ids and thread.is_alive() for thread in threading.enumerate()):
            time.sleep(0.01)
        assert not any(thread.ident in worker_ids and thread.is_alive()
                       for thread in threading.enumerate())
    finally:
        release.set()
        rt.shutdown(budget=1.0)


def test_cancelled_scope_skips_pending_work_and_swallows_callbacks():
    got = []
    rt = tr.Runtime(limits={"cpu": 1})
    scope = rt.scope()
    gate = threading.Event()
    rt.submit("cpu", scope, lambda s: gate.wait(2))
    queued = rt.submit("cpu", scope, lambda s: "late", lambda r, e: got.append(r))
    scope.cancel()
    gate.set()
    queued.result(2)
    assert got == []
    rt.shutdown()


def test_queued_task_past_deadline_delivers_cancelled_once():
    now = [0.0]
    got = []
    rt = tr.Runtime(limits={"cpu": 1})
    scope = tr.Scope(deadline=1.0, clock=lambda: now[0])
    gate = threading.Event()
    rt.submit("cpu", scope, lambda s: gate.wait(2))
    queued = rt.submit("cpu", scope, lambda s: "late", lambda r, e: got.append((r, e)))
    now[0] = 2.0
    gate.set()
    queued.result(2)
    assert len(got) == 1 and got[0][0] is None and isinstance(got[0][1], tr.Cancelled)
    rt.shutdown()


def test_running_task_past_deadline_still_delivers_its_result_once():
    now = [0.0]
    got = []
    rt = tr.Runtime(limits={"cpu": 1})
    scope = tr.Scope(deadline=1.0, clock=lambda: now[0])

    def work(s):
        now[0] = 2.0
        return "done"

    rt.submit("cpu", scope, work, lambda r, e: got.append((r, e))).result(2)
    assert got == [("done", None)]
    rt.shutdown()


def test_explicit_cancel_stays_silent_even_with_a_deadline():
    got = []
    rt = tr.Runtime(limits={"cpu": 1})
    scope = tr.Scope(deadline=60.0)
    gate = threading.Event()
    rt.submit("cpu", scope, lambda s: gate.wait(2))
    queued = rt.submit("cpu", scope, lambda s: "late", lambda r, e: got.append((r, e)))
    scope.cancel()
    gate.set()
    queued.result(2)
    assert got == []
    rt.shutdown()


def test_deadline_cancels_cooperatively():
    now = [0.0]
    scope = tr.Scope(deadline=1.0, clock=lambda: now[0])
    scope.check()
    now[0] = 2.0
    with pytest.raises(tr.Cancelled):
        scope.check()


@pytest.mark.parametrize("budget", [0.0, 0.2])
def test_shutdown_returns_within_budget_even_with_a_hung_task(budget):
    rt = tr.Runtime(limits={"media": 1})
    release, started = threading.Event(), threading.Event()
    running_scope, queued_scope = rt.scope(), rt.scope()
    queued_ran = threading.Event()

    def hang(_scope):
        started.set()
        release.wait(30)

    try:
        running = rt.submit("media", running_scope, hang)
        # The worker must actually enter user code before shutdown. A pending
        # task can be cancelled immediately; it is not evidence of a hang.
        assert running is not None and started.wait(10)
        queued = rt.submit("media", queued_scope, lambda _s: queued_ran.set())
        assert queued is not None and not queued.running()
        began = time.monotonic()
        assert rt.shutdown(budget=budget) is False
        assert time.monotonic() - began < 10.0  # waiting the task out costs 30 s
        assert running.running() and not running.done()
        assert running_scope.revoked and queued_scope.revoked
        assert queued.cancelled() and not queued_ran.is_set()
        assert rt.last_shutdown_overdue == ("pool:media",)
        assert rt.submit("media", rt.scope(), lambda s: 1) is None
        release.set()
        running.result(timeout=5)
        assert rt.shutdown(budget=1.0) is True
        assert rt.last_shutdown_overdue == ()
    finally:
        release.set()
        rt.shutdown(budget=1.0)


def test_shutdown_treats_a_task_that_raised_timeout_error_as_finished():
    # A task may raise the builtin TimeoutError (e.g. a socket timeout); that is
    # a finished task, not a shutdown timeout, so shutdown must stay clean.
    rt = tr.Runtime()
    finished = threading.Event()

    def boom(_scope):
        try:
            raise TimeoutError("task-level socket timeout")
        finally:
            finished.set()

    rt.submit("cpu", rt.scope(), boom)
    assert finished.wait(2.0)
    assert rt.shutdown(budget=1.0) is True


def test_daemon_loop_is_named_counted_and_stopped_by_shutdown():
    rt = tr.Runtime()
    ticks = []

    def loop(scope):
        while not scope.cancelled:
            ticks.append(1)
            time.sleep(0.005)

    thread = rt.spawn_daemon("heartbeat", rt.scope(), loop)
    assert thread.name == "sc-daemon-heartbeat" and rt.daemon_count == 1
    time.sleep(0.05)
    assert rt.shutdown(budget=1.0) is True
    assert rt.daemon_count == 0 and ticks


def test_daemons_do_not_consume_pool_slots():
    rt = tr.Runtime(limits={"network": 1, "disk": 1, "cpu": 1, "media": 1})
    stop = threading.Event()
    for n in range(5):
        rt.spawn_daemon(f"d{n}", rt.scope(), lambda s: stop.wait(5))
    assert rt.daemon_count == 5
    done = threading.Event()
    rt.submit("network", rt.scope(), lambda s: 1, lambda r, e: done.set())
    assert done.wait(1.0)
    stop.set()
    rt.shutdown(0.5)


def test_hung_daemon_is_reported_by_shutdown_within_budget():
    rt = tr.Runtime()
    stop = threading.Event()
    rt.spawn_daemon("stuck", rt.scope(), lambda s: stop.wait(30))   # ignores cancellation
    began = time.monotonic()
    assert rt.shutdown(budget=0.2) is False
    assert time.monotonic() - began < 10.0  # waiting the daemon out costs 30 s
    stop.set()


def test_dying_daemon_is_recorded_and_cancel_is_not_an_error():
    rt = tr.Runtime()

    def boom(scope):
        raise ValueError("lost the socket")

    def polite(scope):
        raise tr.Cancelled()

    rt.spawn_daemon("boom", rt.scope(), boom).join(1)
    rt.spawn_daemon("polite", rt.scope(), polite).join(1)
    assert list(rt.errors) == [("boom", "ValueError")]


def test_spawn_after_shutdown_or_cancel_is_refused():
    rt = tr.Runtime()
    cancelled = rt.scope()
    cancelled.cancel()
    assert rt.spawn_daemon("x", cancelled, lambda s: None) is None
    rt.shutdown(0.1)
    assert rt.spawn_daemon("y", rt.scope(), lambda s: None) is None


def test_process_cleanup_thread_starts_even_if_shutdown_cancels_its_scope():
    rt = tr.Runtime()
    scope = rt.scope()
    scope.cancel()
    started = threading.Event()
    thread = rt.spawn_daemon(
        "process-cleanup", scope, lambda _scope: started.set(),
        daemon=False, run_after_cancel=True,
    )
    assert thread is not None and not thread.daemon
    assert started.wait(1)
    assert rt.shutdown(budget=1.0)


def test_scope_wait_wakes_at_once_on_cancel_and_times_out_otherwise():
    scope = tr.Scope()
    assert scope.wait(0.01) is False
    threading.Timer(0.02, scope.cancel).start()
    began = time.monotonic()
    assert scope.wait(30.0) is True and time.monotonic() - began < 10.0  # a missed wake costs 30 s


def test_spawn_daemon_honours_an_explicit_thread_name():
    rt = tr.Runtime()
    thread = rt.spawn_daemon("loop", rt.scope(), lambda s: None, thread_name="smoothcast-mesh")
    assert thread.name == "smoothcast-mesh"
    thread.join(1)


def test_completed_ephemeral_scopes_are_not_retained():
    import gc
    import weakref

    rt = tr.Runtime()
    refs = []
    try:
        for _ in range(1000):
            scope = rt.scope()
            refs.append(weakref.ref(scope))
            rt.submit("cpu", scope, lambda s: None).result(2)
        del scope
        gc.collect()
        assert sum(ref() is not None for ref in refs) <= 1
    finally:
        rt.shutdown()


def test_shutdown_cancels_scope_retained_by_deferred_delivery():
    import gc
    import weakref

    callbacks, got = [], []
    rt = tr.Runtime(deliver=callbacks.append)
    scope = rt.scope()
    ref = weakref.ref(scope)
    rt.submit("cpu", scope, lambda s: 42, lambda r, e: got.append(r)).result(2)
    del scope
    gc.collect()
    assert ref() is not None
    assert rt.shutdown()
    assert ref().cancelled
    callbacks.pop()()
    assert got == []


def test_completed_futures_retire_without_another_submission():
    rt = tr.Runtime(limits={"cpu": 1})
    release = threading.Event()
    started = threading.Event()
    try:
        first = rt.submit("cpu", rt.scope(), lambda s: release.wait(2))
        second = rt.submit("cpu", rt.scope(), lambda s: (started.set(), release.wait(2)))
        assert first is not None and second is not None
        release.set()
        assert started.wait(2)
        # The single worker invokes completion callbacks before taking the next job.
        with rt._lock:
            assert first not in rt._futures
        second.result(2)
        assert rt.shutdown()
    finally:
        release.set()
        rt.shutdown()


def test_fast_completion_does_not_deadlock_submission():
    rt = tr.Runtime(limits={"cpu": 1})
    try:
        for _ in range(200):
            future = rt.submit("cpu", rt.scope(), lambda s: 42)
            assert future is not None
            future.result(2)
    finally:
        rt.shutdown()


def test_shutdown_cancels_queued_futures_before_waiting_for_running_work():
    rt = tr.Runtime(limits={"cpu": 1})
    started = threading.Event()
    release = threading.Event()

    def work(_scope):
        started.set()
        release.wait(5)

    try:
        running = rt.submit("cpu", rt.scope(), work)
        assert running is not None and started.wait(2)
        queued = rt.submit("cpu", rt.scope(), lambda s: pytest.fail("queued job ran"))
        assert queued is not None
        queued.add_done_callback(lambda _future: release.set())
        # The running job can finish only once shutdown cancels the queued job.
        assert rt.shutdown(budget=1.0)
        assert queued.cancelled()
        assert running.done()
    finally:
        release.set()
        rt.shutdown()


def test_zero_budget_shutdown_ignores_completed_futures():
    rt = tr.Runtime(limits={"cpu": 1})
    future = rt.submit("cpu", rt.scope(), lambda s: None)
    assert future is not None
    future.result(2)
    assert rt.shutdown(budget=0.0)


def test_shutdown_under_load_cancels_every_scope_within_budget():
    """Window close: many running + queued tasks across scopes all end inside the budget."""
    baseline = {t.ident for t in threading.enumerate()}
    rt = tr.Runtime(limits={"network": 2, "disk": 2})
    started, delivered, ran = threading.Event(), [], []
    lock = threading.Lock()

    def cooperative(scope):
        with lock:
            ran.append(1)
        started.set()
        while not scope.wait(0.05):  # wakes at once on cancel
            pass
        raise tr.Cancelled()

    scopes = [rt.scope(deadline=30) for _ in range(10)]
    futures = [rt.submit(cls, scope, cooperative, lambda r, e: delivered.append((r, e)))
               for scope in scopes for cls in ("network", "disk") for _ in range(10)]
    daemon_scope = rt.scope()
    rt.spawn_daemon("loop", daemon_scope, lambda s: [None for _ in iter(lambda: s.wait(0.05), True)])
    assert all(f is not None for f in futures)
    assert started.wait(1)

    t0 = time.monotonic()
    assert rt.shutdown(budget=1.0)
    assert time.monotonic() - t0 < 1.0
    assert rt.last_shutdown_overdue == ()
    assert all(s.cancelled for s in scopes) and daemon_scope.cancelled
    assert all(f.done() for f in futures)
    assert len(ran) <= 4  # queued work never started
    assert rt.submit("network", rt.scope(), cooperative) is None
    assert delivered == []  # nothing reaches the closed window

    end = time.monotonic() + 1.0
    while time.monotonic() < end and any(
            t.ident not in baseline and t.is_alive() and t.name.startswith("sc-")
            for t in threading.enumerate()):
        time.sleep(0.01)
    assert not [t.name for t in threading.enumerate()
                if t.ident not in baseline and t.is_alive() and t.name.startswith("sc-")]


def test_update_checks_and_network_work_have_independent_capacity():
    """Real executors: a saturated network cannot delay checks, or vice versa."""
    import threading
    from types import SimpleNamespace
    import task_runtime
    import portal_update_status as pus

    assert task_runtime.LIMITS["update"] == 1
    rt = task_runtime.Runtime(limits={"network": 1, "update": 1})
    network_entered, network_release = threading.Event(), threading.Event()
    update_entered, update_release = threading.Event(), threading.Event()
    calls = []

    def network_work(_scope):
        network_entered.set()
        network_release.wait(10)

    def check():
        calls.append("check")
        update_entered.set()
        update_release.wait(10)

    runner = SimpleNamespace(check=check)
    try:
        network = rt.submit("network", rt.scope(), network_work)
        assert network_entered.wait(3)
        assert pus.request_check(runner, {"state": "idle"}, manual=True, runtime=rt) == "scheduled"
        assert update_entered.wait(3), "shared network saturation starved update work"
        assert pus.request_check(runner, {"state": "idle"}, manual=True, runtime=rt) == "in_progress"
        assert calls == ["check"]
        # The update is still running, but ordinary network work must proceed.
        network_release.set()
        network.result(3)
        ordinary = rt.submit("network", rt.scope(), lambda _scope: "network ready")
        assert ordinary.result(3) == "network ready"
        assert not runner._portal_check_request[1].done()
        update_release.set()
        runner._portal_check_request[1].result(3)
    finally:
        network_release.set()
        update_release.set()
        assert rt.shutdown(budget=3)


def test_error_journal_releases_payloads_even_before_eviction():
    import gc
    import weakref

    class Payload:
        pass

    class UnprintableError(Exception):
        def __str__(self):
            raise AssertionError("diagnostics must not format raw exceptions")

    refs = []
    rt = tr.Runtime()

    def fail(_scope):
        payload = Payload()
        refs.append(weakref.ref(payload))
        try:
            raise ValueError(payload)
        except ValueError as cause:
            raise UnprintableError(payload) from cause

    try:
        thread = rt.spawn_daemon("payload", rt.scope(), fail)
        thread.join(2)
        assert not thread.is_alive()
        gc.collect()
        assert len(refs) == 1 and refs[0]() is None
        assert rt.errors.snapshot() == (1, 0, (("payload", "UnprintableError"),))
    finally:
        rt.shutdown()


def test_error_journal_bounds_concurrent_writers_and_consistent_snapshots():
    from concurrent.futures import ThreadPoolExecutor

    journal = tr.ErrorJournal()

    def fail_many(worker):
        for index in range(200):
            journal.append((f"worker-{worker}", ValueError(index)))
            total, dropped, recent = journal.snapshot()
            assert dropped == total - len(recent)
            assert len(recent) <= journal.CAPACITY
            assert all(kind == "ValueError" for _, kind in recent)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(fail_many, range(4)))
    assert journal.snapshot()[:2] == (800, 736)
    assert len(journal) == 64
    assert "800" in repr(journal)
    journal.append(("x" * 10000, ValueError("private raw message")))
    assert len(list(journal)[-1][0]) == 96
    assert "private raw message" not in repr(journal)


def test_dispatcher_releases_failed_callback_frames_and_bounds_diagnostics():
    import gc
    import weakref

    class Payload:
        pass

    refs, scheduled, seen = [], [], []
    dispatcher = CoalescingDispatcher(scheduled.append, clock=lambda: 0.0)

    def fail():
        payload = Payload()
        refs.append(weakref.ref(payload))
        raise RuntimeError(payload)

    for _ in range(100):
        dispatcher(fail)
    dispatcher(lambda: seen.append("healthy"))
    while scheduled:
        scheduled.pop(0)()
    gc.collect()
    assert len(refs) == 100 and all(ref() is None for ref in refs)
    assert seen == ["healthy"]
    assert dispatcher.errors.snapshot() == (
        100, 36, (("ui-callback", "RuntimeError"),) * 64)


def test_runtime_error_journal_does_not_change_direct_error_delivery():
    rt = tr.Runtime()
    seen = []
    original = ValueError("direct result")

    def fail(_scope):
        raise original

    try:
        rt.submit("cpu", rt.scope(), fail, lambda _result, error: seen.append(error)).result(2)
        assert seen == [original]
        assert not rt.errors
    finally:
        rt.shutdown()


def test_managed_daemon_can_initiate_shutdown_without_joining_itself(monkeypatch):
    import error_log

    rt = tr.Runtime(limits={"cpu": 1})
    reports, logged = [], []
    monkeypatch.setattr(error_log, "log", lambda message, **kwargs: logged.append(kwargs["code"]))
    entered, released = threading.Event(), threading.Event()

    def cooperative(scope):
        entered.set()
        scope.wait(5)
        released.set()

    def close(_scope):
        reports.append(rt.shutdown(budget=2))

    try:
        future = rt.submit("cpu", rt.scope(), cooperative)
        assert future is not None and entered.wait(2)
        daemon = rt.spawn_daemon("self-close", rt.scope(), close)
        assert daemon is not None
        daemon.join(5)
        assert not daemon.is_alive()
        assert reports == [False] and not rt.errors
        assert released.is_set() and future.done()
        assert rt.last_shutdown_overdue == ("thread:sc-daemon-self-close",)
        assert logged == ["runtime.shutdown_budget_missed"]
        # The first shutdown must also close the executor, not just refuse
        # submissions through the wrapper's closed flag.
        with pytest.raises(RuntimeError, match="shutdown"):
            rt._pools["cpu"].submit(lambda: None)
        assert rt.shutdown(budget=1)
        assert rt.last_shutdown_overdue == ()
    finally:
        rt.shutdown(budget=1)


@pytest.mark.parametrize("inline_delivery", [False, True])
def test_shutdown_from_pool_never_waits_for_its_own_future(monkeypatch, inline_delivery):
    """Skip the exact caller, still wait for unrelated work and cancel queued work."""
    rt = tr.Runtime(limits={"cpu": 1, "disk": 1})
    go, release, other_started = threading.Event(), threading.Event(), threading.Event()
    waited, result = [], []
    original_wait = tr._wait

    def shutdown():
        result.append((rt.shutdown(budget=0.5), rt.last_shutdown_overdue))

    def work(_scope):
        assert go.wait(2)
        if not inline_delivery:
            shutdown()

    def independent(_scope):
        other_started.set()
        assert release.wait(3)

    def wait(future, timeout):
        waited.append(future)
        if future is other:
            release.set()
        return original_wait(future, timeout)

    try:
        other = rt.submit("disk", rt.scope(), independent)
        assert other is not None and other_started.wait(2)
        scope = rt.scope()
        caller = rt.submit("cpu", scope, work,
                           (lambda _r, _e: shutdown()) if inline_delivery else None)
        assert caller is not None
        queued_scope = rt.scope()
        queued = rt.submit("cpu", queued_scope, lambda _s: pytest.fail("queued job ran"))
        assert queued is not None
        monkeypatch.setattr(tr, "_wait", wait)
        go.set()
        caller.result(3)
        assert result == [(False, ("pool:cpu",))]
        assert caller not in waited and other in waited
        assert other.done() and queued.cancelled()
        assert scope.cancelled and queued_scope.cancelled
        assert rt.submit("disk", rt.scope(), lambda _s: None) is None
        assert rt.shutdown(budget=0.5)
        assert rt.last_shutdown_overdue == ()
    finally:
        go.set()
        release.set()
        rt.shutdown(budget=1.0)
