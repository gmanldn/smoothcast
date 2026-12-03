"""owner_loop: the state owner's timers with GLib semantics and no GTK (#2007)."""
from __future__ import annotations

import threading
import time

import pytest

import owner_loop
from owner_loop import OwnerLoop


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_unconfigured_owner_refuses_instead_of_never_firing(monkeypatch):
    monkeypatch.setattr(owner_loop, "_backend", None)
    with pytest.raises(RuntimeError, match="did not install its loop"):
        owner_loop.idle_add(lambda: False)


def test_module_calls_delegate_to_the_installed_backend(monkeypatch):
    loop = OwnerLoop()
    monkeypatch.setattr(owner_loop, "_backend", None)
    owner_loop.install(loop)
    seen = []
    source = owner_loop.timeout_add(0, seen.append, "x")
    assert isinstance(source, int) and source > 0
    loop.run_pending()
    assert seen == ["x"]
    assert owner_loop.installed() is loop


def test_idle_runs_once_when_falsy_and_repeats_when_truthy():
    loop = OwnerLoop()
    calls = []
    loop.idle_add(lambda: calls.append("once") and False)
    count = {"n": 0}

    def thrice():
        count["n"] += 1
        return count["n"] < 3

    loop.idle_add(thrice)
    for _ in range(5):
        loop.run_pending()
    assert calls == ["once"] and count["n"] == 3


def test_timeouts_fire_at_their_interval_and_repeat_on_the_same_cadence():
    clock = Clock()
    loop = OwnerLoop(clock=clock)
    ticks = []
    loop.timeout_add(250, lambda: ticks.append(clock.now) or True)
    loop.timeout_add_seconds(1, lambda: ticks.append(("s", clock.now)) and False)
    assert loop.run_pending() == 0
    clock.now += 0.25
    loop.run_pending()
    clock.now += 0.25
    loop.run_pending()
    clock.now += 0.5
    loop.run_pending()
    assert ticks == [100.25, 100.5, 101.0, ("s", 101.0)]


def test_source_remove_cancels_pending_and_repeating_sources():
    clock = Clock()
    loop = OwnerLoop(clock=clock)
    fired = []
    pending = loop.timeout_add(100, lambda: fired.append("pending"))
    repeating = loop.timeout_add(100, lambda: fired.append("repeat") or True)
    assert loop.source_remove(pending) is True
    assert loop.source_remove(pending) is False
    clock.now += 0.1
    loop.run_pending()
    assert loop.source_remove(repeating) is True
    clock.now += 0.1
    loop.run_pending()
    assert fired == ["repeat"]


def test_a_callback_may_remove_its_own_source():
    loop = OwnerLoop()
    seen = []
    holder = {}

    def once_then_remove():
        seen.append(1)
        loop.source_remove(holder["id"])
        return True

    holder["id"] = loop.idle_add(once_then_remove)
    for _ in range(3):
        loop.run_pending()
    assert seen == [1]


def test_a_failing_callback_is_reported_and_the_owner_continues():
    errors = []
    loop = OwnerLoop(on_error=errors.append)
    seen = []
    loop.idle_add(lambda: 1 / 0)
    loop.idle_add(lambda: seen.append("next"))
    loop.run_pending()
    loop.run_pending()
    assert seen == ["next"] and isinstance(errors[0], ZeroDivisionError)


def test_a_raising_error_reporter_does_not_stop_the_owner(capsys):
    def reporter(exc):
        raise RuntimeError("reporter broke")

    loop = OwnerLoop(on_error=reporter)
    seen = []
    failing = loop.idle_add(lambda: 1 / 0)
    loop.idle_add(lambda: seen.append("next"))
    assert loop.run_pending() == 2
    assert seen == ["next"]
    assert loop.source_remove(failing) is False  # bookkeeping finished
    assert "reporter broke" in capsys.readouterr().err


def test_extra_arguments_pass_through_like_glib():
    loop = OwnerLoop()
    seen = []
    loop.idle_add(lambda a, b: seen.append((a, b)), 1, "two")
    loop.run_pending()
    assert seen == [(1, "two")]


def test_invalid_intervals_are_rejected():
    loop = OwnerLoop()
    for bad in (-1, 1.5, "10", None):
        with pytest.raises(ValueError):
            loop.timeout_add(bad, lambda: False)
        with pytest.raises(ValueError):
            loop.timeout_add_seconds(bad, lambda: False)
    with pytest.raises(TypeError):
        loop.idle_add("not callable")


def test_run_owns_a_thread_and_other_threads_schedule_safely():
    loop = OwnerLoop()
    seen = []
    owner = threading.Thread(target=loop.run, daemon=True)
    owner.start()
    done = threading.Event()

    def on_owner():
        seen.append(loop.is_owner_thread())
        done.set()

    workers = [threading.Thread(target=lambda: loop.idle_add(on_owner)) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert done.wait(2)
    deadline = time.monotonic() + 2
    while len(seen) < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    loop.quit()
    owner.join(2)
    assert seen == [True] * 4 and not owner.is_alive()
    assert not loop.is_owner_thread()


def test_ordering_and_repeat_semantics_match_glib():
    GLib = pytest.importorskip("gi.repository.GLib")

    def record(store, loop_quit):
        state = {"n": 0}

        def repeat():
            state["n"] += 1
            store.append(("repeat", state["n"]))
            return state["n"] < 3

        def once():
            store.append(("once",))
            return False

        def finish():
            store.append(("end",))
            loop_quit()
            return False
        return repeat, once, finish

    glib_seen: list = []
    context = GLib.MainContext.new()
    context.push_thread_default()
    try:
        main = GLib.MainLoop.new(context, False)
        repeat, once, finish = record(glib_seen, main.quit)
        for callback in (repeat, once):
            source = GLib.idle_source_new()
            source.set_callback(lambda _data=None, cb=callback: cb())
            source.attach(context)
        end = GLib.timeout_source_new(50)
        end.set_callback(lambda _data=None: finish())
        end.attach(context)
        main.run()
    finally:
        context.pop_thread_default()

    ours: list = []
    loop = OwnerLoop()
    repeat, once, finish = record(ours, loop.quit)
    loop.idle_add(repeat)
    loop.idle_add(once)
    loop.timeout_add(50, finish)
    loop.run()
    assert ours == glib_seen


def test_repeating_idle_source_runs_once_per_pass_and_quit_still_works():
    # A truthy idle callback must not trap run_pending forever (#2413).
    loop = OwnerLoop()
    count = {"n": 0}

    def forever():
        count["n"] += 1
        if count["n"] == 50:
            loop.quit()
        return True

    loop.idle_add(forever)
    assert loop.run_pending() == 1
    owner = threading.Thread(target=loop.run, daemon=True)
    owner.start()
    owner.join(2)
    assert not owner.is_alive()


def test_a_raising_error_reporter_does_not_stop_the_owner(capsys):
    # A broken on_error must not end the loop or leak the failed source (#2414).
    def reporter(exc):
        raise RuntimeError("reporter broke")

    loop = OwnerLoop(on_error=reporter)
    seen = []
    failing = loop.idle_add(lambda: 1 / 0)
    loop.idle_add(lambda: seen.append("next"))
    loop.run_pending()
    assert seen == ["next"]
    assert loop.source_remove(failing) is False
    assert "reporter broke" in capsys.readouterr().err
