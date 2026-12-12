"""P1 #194: bounded headless concurrency and main-context callback contracts."""
from __future__ import annotations

from queue import Empty, Queue
import sys
import threading

import pytest

from async_jobs import UserFacingError, WorkDomains


def fixture(limits=None):
    callbacks = Queue()
    errors = []
    pool = WorkDomains(
        lambda callback: callbacks.put(callback),
        on_error=lambda message, **kwargs: errors.append(message),
        limits=limits or {"media": (1, 1), "status": (1, 2),
                          "transport": (1, 2)},
    )
    return pool, callbacks, errors


def deliver(callbacks, *, timeout=3.0):
    callback = callbacks.get(timeout=timeout)
    assert callback() is False  # one-shot GLib idle
    callbacks.task_done()


def test_media_conversion_cannot_starve_device_status_or_transport():
    pool, callbacks, _ = fixture()
    media_started, release_media = threading.Event(), threading.Event()
    status_done, transport_done = threading.Event(), threading.Event()
    try:
        assert pool.submit(
            lambda: (media_started.set(), release_media.wait(3)),
            domain="media",
        )
        assert media_started.wait(2), "media worker never started"
        assert pool.submit(lambda: status_done.set(), domain="status")
        assert pool.submit(lambda: transport_done.set(), domain="transport")
        assert status_done.wait(2), "status was stuck behind media preparation"
        assert transport_done.wait(2), "transport was stuck behind media preparation"
        assert not release_media.is_set()
    finally:
        release_media.set()
        pool.shutdown()


def test_queue_capacity_is_bounded_and_rejected_task_gets_failure_callback():
    pool, callbacks, errors = fixture()
    running, release = threading.Event(), threading.Event()
    seen = []
    try:
        assert pool.submit(
            lambda: (running.set(), release.wait(3)), domain="media",
        )
        assert running.wait(2)
        assert pool.submit(lambda: seen.append("queued"), domain="media")
        assert pool.submit(
            lambda: seen.append("overflow"), domain="media",
            failed=lambda message: seen.append(message),
        ) is False
        deliver(callbacks)
        assert seen == ["Media work queue is busy; retry shortly"]
        assert len(pool._workers["media"]) == 1
        assert errors and "queue is busy" in errors[0]
    finally:
        release.set()
        pool.shutdown()


def test_callbacks_are_dispatched_not_called_on_workers():
    """INV-007: Blocking I/O callbacks must be delivered on the main context."""
    pool, callbacks, _ = fixture()
    submitted_from = threading.get_ident()
    seen = []
    try:
        def work():
            seen.append(("work", threading.get_ident()))
            return "done"
        assert pool.submit(
            work, done=lambda result: seen.append(("callback", threading.get_ident(), result)),
            domain="status",
        )
        deliver(callbacks)
        assert seen[0][0] == "work" and seen[0][1] != submitted_from
        assert seen[1] == ("callback", submitted_from, "done")
    finally:
        pool.shutdown()


def test_stale_owner_validation_occurs_on_main_context_and_drops_reply():
    pool, callbacks, _ = fixture()
    selected = {"generation": 1}
    seen = []
    try:
        assert pool.submit(
            lambda: 42,
            domain="transport",
            done=seen.append,
            valid=lambda: selected["generation"] == 1,
        )
        callback = callbacks.get(timeout=3)
        selected["generation"] = 2
        assert callback() is False
        assert seen == []
        callbacks.task_done()
    finally:
        pool.shutdown()


def test_failure_is_reported_without_exposing_the_exception():
    callbacks = Queue()
    details = []
    pool = WorkDomains(
        callbacks.put,
        on_error=lambda _message, *, exc_info: details.append(sys.exc_info()[1] if exc_info else None),
    )
    seen = []
    try:
        def fail():
            raise OSError("Could not open /private/media/film.mkv")
        assert pool.submit(fail, failed=seen.append, domain="transport")
        deliver(callbacks)
        assert seen == ["Check that the receiver is connected, then try again."]
        assert len(details) == 1 and "/private/media/film.mkv" in str(details[0])
        assert pool.submit(lambda: "recovered", done=seen.append, domain="transport")
        deliver(callbacks)
        assert seen[-1] == "recovered"
    finally:
        pool.shutdown()


@pytest.mark.parametrize("wrapped", [False, True])
def test_expected_failure_preserves_only_reviewed_copy(wrapped):
    pool, callbacks, _errors = fixture()
    shown = "The selected subtitle track is unavailable. Choose another track."
    seen = []
    try:
        def fail():
            problem = UserFacingError(shown, detail="/private/media/film.mkv")
            if wrapped:
                raise RuntimeError("Raw wrapper output") from problem
            raise problem

        assert pool.submit(fail, failed=seen.append, domain="media")
        deliver(callbacks)
        assert seen == [shown]
    finally:
        pool.shutdown()


def test_callback_failure_logs_a_stable_code_and_command_trace():
    from command_trace import scope

    pool, callbacks, failures = fixture()
    try:
        with scope("desktop", "play_pause") as trace:
            def broken_callback(_value):
                raise OSError("Private callback failure")

            assert pool.submit(lambda: "done", done=broken_callback, domain="transport")
        deliver(callbacks)
        assert len(failures) == 1
        assert "[code:internal.unexpected]" in failures[0]
        assert f"[command:{trace.id}]" in failures[0]
        assert "Private callback failure" not in failures[0]
    finally:
        pool.shutdown()


def test_dispatch_failure_logs_a_stable_code_and_command_trace():
    from command_trace import scope

    failed = threading.Event()
    messages = []

    def dispatch(_callback):
        raise OSError("Private dispatch failure")

    pool = WorkDomains(
        dispatch,
        on_error=lambda message, **_kwargs: (messages.append(message), failed.set()),
        limits={"transport": (1, 2)},
    )
    try:
        with scope("desktop", "pause") as trace:
            assert pool.submit(lambda: "done", done=lambda _value: None,
                               domain="transport")
        assert failed.wait(3), "dispatch failure was not reported"
        assert len(messages) == 1
        assert "[code:internal.unexpected]" in messages[0]
        assert f"[command:{trace.id}]" in messages[0]
        assert "Private dispatch failure" not in messages[0]
    finally:
        pool.shutdown()


def test_shutdown_discards_pending_jobs_and_already_scheduled_callbacks():
    pool, callbacks, _ = fixture()
    started, release = threading.Event(), threading.Event()
    ran = []
    try:
        assert pool.submit(
            lambda: (started.set(), release.wait(3)), done=lambda _: ran.append("active"),
            domain="media",
        )
        assert started.wait(2)
        assert pool.submit(lambda: ran.append("pending"), domain="media")
        pool.shutdown()
        assert all(scope.cancelled for scope in pool._worker_scopes["media"])
        release.set()
        assert pool.submit(lambda: ran.append("late"), domain="media") is False
        pool._workers["media"][0].join(timeout=2)
        assert not pool._workers["media"][0].is_alive()
        while True:
            try:
                callback = callbacks.get_nowait()
            except Empty:
                break
            assert callback() is False
            callbacks.task_done()
        assert not ran
    finally:
        release.set()
        pool.shutdown()


def test_invalid_domains_and_limits_fail_early():
    with pytest.raises(ValueError, match="workers"):
        WorkDomains(lambda cb: cb(), limits={"media": (2, 1)})
    pool, callbacks, _ = fixture()
    try:
        with pytest.raises(ValueError, match="Unknown Async"):
            pool.submit(lambda: None, domain="unknown")
    finally:
        pool.shutdown()


def test_work_domains_are_inherited_by_the_owner_adapter_without_importing_gtk():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    # The windowless host wires its owner-loop dispatcher into the GTK-free ui_async owner (#2007).
    owner_source = "".join((root / "src" / name).read_text("utf-8")
                           for name in ("cast_host.py", "ui_async.py"))
    # Queue and discovery work live in the GTK-free cores (#3171, slice 7a);
    # the hosts hand them the same Async.run owner.
    queue_source = (root / "src" / "queue_core.py").read_text("utf-8")
    session_source = "".join((root / "src" / name).read_text("utf-8")
                             for name in ("cast_session.py", "cast_path.py"))
    assert "async_jobs.WorkDomains(" in owner_source
    assert "CoalescingDispatcher(owner_loop.idle_add)" in owner_source
    assert "task_runtime.configure(dispatcher)" in owner_source
    assert "ui_async.configure(dispatcher)" in owner_source
    assert "_owner(), on_error=_log_job_error" in owner_source
    assert "runtime.shutdown(budget=0.75)" in owner_source
    assert 'domain="media"' in queue_source
    adapter_source = (root / "src" / "cast_queue.py").read_text("utf-8")
    assert "queue_core.enqueue(" in adapter_source and "run_async=Async.run" in adapter_source
    discovery_source = (root / "src" / "headless_discovery.py").read_text("utf-8")
    discovery_core = (root / "src" / "device_discovery_core.py").read_text("utf-8")
    # The daemon's scan scheduler runs on the directory's own background runner (never the owner
    # thread), its completion is generation-fenced, and protocol scans run separately.
    assert 'self._run(self._source, done=lambda devices: self._finish_scan(ticket, devices),' in discovery_source
    assert 'failed=lambda message: self._finish_scan(ticket, failure=message),' in discovery_source
    assert 'ticket is not self._scan_ticket' in discovery_source
    assert 'runtime.submit("network_probe"' in discovery_source
    assert "run: Callable[..., None] = _background" in discovery_source
    assert "device_discovery_core.scan_receivers(" in discovery_source
    assert 'runtime.submit("discovery_protocol"' in discovery_core
    assert 'domain="discovery"' in discovery_core
    for domain in ("transport", "status", "media", "cast_start"):
        assert f'domain="{domain}"' in session_source


def test_cast_start_does_not_wait_behind_saturated_media_workers():
    from async_jobs import DEFAULT_LIMITS

    pool = WorkDomains(lambda callback: callback())
    release = threading.Event()
    started = [threading.Event() for _ in range(DEFAULT_LIMITS["media"][0])]
    cast_started = threading.Event()
    try:
        for event in started:
            assert pool.submit(lambda e=event: (e.set(), release.wait(5)),
                               domain="media")
        assert all(event.wait(2) for event in started)
        for _ in range(DEFAULT_LIMITS["media"][1]):
            assert pool.submit(lambda: release.wait(5), domain="media")
        assert pool.submit(cast_started.set, domain="cast_start")
        assert cast_started.wait(2), "Play Now queued behind background media"
        assert not release.is_set()
    finally:
        release.set()
        pool.shutdown()


def test_thread_inventory_reports_live_threads_and_drops_finished_threads():
    from async_jobs import thread_inventory
    started, release = threading.Event(), threading.Event()

    def work():
        started.set()
        release.wait(3)

    thread = threading.Thread(target=work, name="sc-inventory-test", daemon=True)
    thread.start()
    try:
        assert started.wait(2)
        rows = thread_inventory()
        assert any("sc-inventory-test" in row and "daemon" in row and "alive" in row
                   for row in rows)
        assert any(" · main · alive" in row for row in rows)
    finally:
        release.set()
        thread.join(timeout=3)
    assert not any("sc-inventory-test" in row for row in thread_inventory())


def test_dead_domain_worker_is_replaced_on_next_submission():
    pool, callbacks, _ = fixture({"media": (1, 2)})
    def fatal():
        raise SystemExit("worker exited")
    results = []
    try:
        assert pool.submit(fatal, domain="media")
        previous = pool._workers["media"][0]
        previous.join(timeout=2)
        assert not previous.is_alive()
        assert pool.submit(lambda: 42, done=results.append, domain="media")
        deliver(callbacks, timeout=2)
        assert results == [42]
        assert len(pool._workers["media"]) == 1
        assert pool._workers["media"][0] is not previous
        assert pool._workers["media"][0].is_alive()
    finally:
        pool.shutdown()


def test_refill_failure_preserves_surviving_worker_and_rejects_new_work(monkeypatch):
    pool, callbacks, _ = fixture({"media": (2, 2)})
    started, release = threading.Event(), threading.Event()
    dead = []
    results, failures = [], []
    fatal_entered = threading.Event()

    def hold():
        started.set()
        assert release.wait(5)
        return "held"

    def fatal():
        dead.append(threading.current_thread())
        fatal_entered.set()
        raise SystemExit("worker exited")

    try:
        assert pool.submit(hold, done=results.append, domain="media")
        assert started.wait(2)
        assert pool.submit(fatal, domain="media")
        assert fatal_entered.wait(2)
        dead[0].join(timeout=2)
        assert not dead[0].is_alive()
        with monkeypatch.context() as patch:
            patch.setattr(pool._runtime, "spawn_daemon", lambda *a, **kw: None)
            assert not pool.submit(lambda: "rejected", failed=failures.append, domain="media")
            assert len(pool._workers["media"]) == 1
            assert not pool._worker_scopes["media"][0].cancelled
            deliver(callbacks)
            assert failures == ["Background work runtime is closed"]
        release.set()
        deliver(callbacks)
        assert results == ["held"]
        assert pool.submit(lambda: "replacement", done=results.append, domain="media")
        deliver(callbacks)
        assert results == ["held", "replacement"]
        assert len(pool._workers["media"]) == 2
    finally:
        release.set()
        pool.shutdown()
