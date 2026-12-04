"""Host-wide process budget helper (#2566)."""
from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import process_budget as pb  # noqa: E402

posix = pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX here")


def test_default_slots_bounds():
    assert pb.default_slots(available_mib=100, cpus=64) == 1
    assert pb.default_slots(available_mib=10**6, cpus=64) == pb.MAX_SLOTS
    assert pb.default_slots(available_mib=10**6, cpus=1) == 1
    assert pb.default_slots(available_mib=2400, cpus=64) == 4


def test_memory_and_cpu_pressure_shrink_the_pool_but_never_below_one():
    assert pb.default_slots(available_mib=0, cpus=64) == 1
    assert pb.default_slots(available_mib=-5, cpus=64) == 1
    assert pb.default_slots(available_mib=pb.WORKER_MIB * 3 - 1, cpus=64) == 2
    assert pb.default_slots(available_mib=pb.WORKER_MIB * 3, cpus=64) == 3
    assert pb.default_slots(available_mib=10**6, cpus=3) == 1   # CPU pressure alone also caps


def test_meminfo_is_read_and_unreadable_meminfo_falls_back_to_cpus(monkeypatch):
    import builtins
    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        if path == "/proc/meminfo":
            import io
            return io.StringIO("MemTotal: 99999999 kB\nMemAvailable: %d kB\n" % (pb.WORKER_MIB * 1024 * 2))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    assert pb.default_slots(cpus=64) == 2

    def broken_open(path, *args, **kwargs):
        if path == "/proc/meminfo":
            raise OSError("no /proc")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", broken_open)
    assert pb.default_slots(cpus=8) == 4


def test_permits_are_exclusive_and_bounded_wait(tmp_path):
    first = pb.acquire(1, 0, tmp_path)
    started = time.monotonic()
    with pytest.raises(pb.BudgetWaitExceeded):
        pb.acquire(1, 0.3, tmp_path)
    assert 0.25 <= time.monotonic() - started < 3
    first.release()
    pb.acquire(1, 0, tmp_path).release()


def test_pool_hands_out_distinct_slots(tmp_path):
    permits = [pb.acquire(3, 0, tmp_path) for _ in range(3)]
    assert sorted(p.index for p in permits) == [0, 1, 2]
    with pytest.raises(pb.BudgetWaitExceeded):
        pb.acquire(3, 0, tmp_path)
    for permit in permits:
        permit.release()


def _hold(root, ready):
    held = pb.acquire(1, 0, Path(root))  # noqa: F841 - keep the lock open
    ready.set()
    time.sleep(60)


@posix
def test_crashed_holder_frees_permit(tmp_path):
    ctx = multiprocessing.get_context("fork")
    ready = ctx.Event()
    proc = ctx.Process(target=_hold, args=(str(tmp_path), ready))
    proc.start()
    try:
        assert ready.wait(10)
        with pytest.raises(pb.BudgetWaitExceeded):
            pb.acquire(1, 0, tmp_path)
    finally:
        proc.kill()
        proc.join()
    pb.acquire(1, 2, tmp_path).release()


def test_run_bounded_ok_and_failed(tmp_path):
    ok = pb.run_bounded([sys.executable, "-c", "print('hi')"], timeout=20, slots=1, root=tmp_path)
    assert (ok.status, ok.returncode, ok.output.strip()) == ("ok", 0, "hi")
    bad = pb.run_bounded([sys.executable, "-c", "raise SystemExit(3)"], timeout=20, slots=1, root=tmp_path)
    assert (bad.status, bad.returncode) == ("failed", 3)
    pb.acquire(1, 0, tmp_path).release()  # permit released after each run


def test_budget_wait_is_reported_not_skipped(tmp_path):
    with pb.acquire(1, 0, tmp_path):
        result = pb.run_bounded([sys.executable, "-c", "pass"], timeout=5, wait=0.2,
                                slots=1, root=tmp_path)
    assert result.status == "budget-wait" and result.returncode is None


@posix
def test_timeout_kills_descendants(tmp_path):
    marker = tmp_path / "child.pid"
    code = ("import subprocess,sys,time;"
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            f"open({str(marker)!r},'w').write(str(p.pid));time.sleep(60)")
    result = pb.run_bounded([sys.executable, "-c", code], timeout=5, slots=1, root=tmp_path)
    assert result.status == "timeout"
    pid = int(marker.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        # a zombie reparented to init disappears shortly after the kill
        time.sleep(0.1)
    else:
        pytest.fail("descendant survived the timeout")
    pb.acquire(1, 0, tmp_path).release()


@posix
def test_cli_exit_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    assert pb.main(["--slots", "1", "--", sys.executable, "-c", "raise SystemExit(0)"]) == 0
    assert pb.main(["--slots", "1", "--timeout", "1", "--", sys.executable, "-c",
                    "import time;time.sleep(30)"]) == 124


def test_forty_workers_never_exceed_slots_and_none_starve(tmp_path):
    import threading

    slots, workers = 4, 40
    lock, state = threading.Lock(), {"now": 0, "peak": 0, "done": 0}
    errors: list[BaseException] = []

    def work():
        try:
            with pb.acquire(slots, 60, tmp_path):
                with lock:
                    state["now"] += 1
                    state["peak"] = max(state["peak"], state["now"])
                time.sleep(0.01)
                with lock:
                    state["now"] -= 1
                    state["done"] += 1
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(90)
    assert not errors
    assert state["done"] == workers
    assert 1 <= state["peak"] <= slots


def test_cancelled_waiter_leaves_pool_usable(tmp_path):
    held = pb.acquire(1, 0, tmp_path)
    with pytest.raises(pb.BudgetWaitExceeded):
        pb.acquire(1, 0.1, tmp_path)  # a waiter that gives up must not leak a lock
    held.release()
    again = pb.acquire(1, 0, tmp_path)
    assert again.index == 0
    again.release()


def test_weighted_reservation_releases_all_slots(tmp_path):
    with pb.acquire(4, 0, tmp_path, weight=3) as permit:
        assert len(permit.indices) == 3
        with pb.acquire(4, 0, tmp_path) as other:
            assert other.index not in permit.indices
            with pytest.raises(pb.BudgetWaitExceeded):
                pb.acquire(4, 0, tmp_path)
    with pb.acquire(4, 0, tmp_path, weight=4) as permit:
        assert len(permit.indices) == 4


def test_partial_weighted_reservation_never_leaks(tmp_path):
    with pb.acquire(3, 0, tmp_path, weight=2):
        with pytest.raises(pb.BudgetWaitExceeded):
            pb.acquire(3, 0, tmp_path, weight=2)
        with pb.acquire(3, 0, tmp_path):
            pass
    with pb.acquire(3, 0, tmp_path, weight=3):
        pass


def test_impossible_weight_does_not_launch(tmp_path):
    result = pb.run_bounded(["never-launch-this-command"], timeout=1, wait=0,
                            slots=2, root=tmp_path, weight=3)
    assert result.status == "budget-wait"
    assert result.returncode is None


@pytest.mark.parametrize("kwargs", [{"slots": 0}, {"slots": 9}, {"weight": 0},
                                    {"weight": 9}, {"wait": float("inf")}])
def test_invalid_capacity_rejected(tmp_path, kwargs):
    with pytest.raises(ValueError):
        pb.acquire(root=tmp_path, **kwargs)


def test_timeout_output_drain_is_bounded_and_preserves_partial_output(monkeypatch, tmp_path):
    from unittest.mock import Mock

    proc = Mock()
    proc.communicate.side_effect = [
        pb.subprocess.TimeoutExpired("test", 1, output=b"before"),
        pb.subprocess.TimeoutExpired("test", pb.CLEANUP_SECONDS, output=b"before after"),
    ]
    proc.wait.side_effect = pb.subprocess.TimeoutExpired("test", pb.CLEANUP_SECONDS)
    monkeypatch.setattr(pb.subprocess, "Popen", lambda *args, **kwargs: proc)
    monkeypatch.setattr(pb, "_kill_group", lambda p: None)
    result = pb.run_bounded(["test"], timeout=1, slots=1, root=tmp_path)
    assert result.status == "timeout" and result.returncode is None
    assert result.output.startswith("before after\n")
    assert "UNVERIFIED: process output cleanup incomplete" in result.output
    assert proc.communicate.call_count == 2
    assert proc.communicate.call_args.kwargs == {"timeout": pb.CLEANUP_SECONDS}
    proc.wait.assert_called_once_with(timeout=pb.CLEANUP_SECONDS)
    proc.kill.assert_called_once()
    pb.acquire(1, 0, tmp_path).release()


def test_windows_taskkill_timeout_still_attempts_leader_kill(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    proc = Mock(pid=123)
    kill = Mock(side_effect=pb.subprocess.TimeoutExpired("taskkill", pb.CLEANUP_SECONDS))
    monkeypatch.setattr(pb, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(pb.subprocess, "run", kill)
    pb._kill_group(proc)
    assert kill.call_args.kwargs["timeout"] == pb.CLEANUP_SECONDS
    proc.kill.assert_called_once()


def test_waiters_are_served_in_arrival_order(tmp_path):
    """FIFO: with one slot, early waiters win even if a later one polls at a luckier moment."""
    import threading
    first = pb.acquire(slots=1, wait=5, root=tmp_path)
    order, threads = [], []

    def waiter(name):
        with pb.acquire(slots=1, wait=20, root=tmp_path):
            order.append(name)
            time.sleep(0.05)

    for name in "BCDE":
        t = threading.Thread(target=waiter, args=(name,))
        t.start()
        threads.append(t)
        time.sleep(0.15)  # distinct arrival times
    first.release()
    for t in threads:
        t.join(30)
    assert order == list("BCDE")


def test_dead_waiter_does_not_block_the_queue(tmp_path):
    """A waiter that crashed (ticket lock gone) is skipped, never a head-of-line blocker."""
    (tmp_path / "q-00000000000000000001-1-dead").write_text("")  # no live lock holder
    with pb.acquire(slots=1, wait=5, root=tmp_path):
        pass
    assert not list(tmp_path.glob("q-*dead"))


def test_timed_out_waiter_leaves_no_ticket(tmp_path):
    held = pb.acquire(slots=1, wait=5, root=tmp_path)
    try:
        pb.acquire(slots=1, wait=0.3, root=tmp_path)
    except pb.BudgetWaitExceeded:
        pass
    held.release()
    assert not list(tmp_path.glob("q-*"))


def test_run_bounded_with_a_held_permit_does_not_requeue_or_release_it(tmp_path):
    permit = pb.acquire(slots=1, wait=2, root=tmp_path)
    res = pb.run_bounded([sys.executable, "-c", "print(1)"], timeout=10, wait=0, slots=1, root=tmp_path, permit=permit)
    assert res.status == "ok"  # would be budget-wait if it queued behind its own permit
    assert permit._handles  # still held: the caller releases it
    permit.release()


def test_children_see_permit_held(tmp_path):
    """run_bounded exports SMOOTHCAST_PERMIT_HELD so a child pytest never re-queues (idea: slot 3)."""
    code = "import os;print(os.environ.get('SMOOTHCAST_PERMIT_HELD'))"
    own = pb.run_bounded([sys.executable, "-c", code], timeout=10, wait=2, slots=1, root=tmp_path)
    assert own.output.strip() == "1"


def test_children_see_permit_held_when_the_caller_passed_the_permit(tmp_path):
    code = "import os;print(os.environ.get('SMOOTHCAST_PERMIT_HELD'))"
    held = pb.acquire(slots=1, wait=2, root=tmp_path)
    try:
        res = pb.run_bounded([sys.executable, "-c", code], timeout=10, wait=0, slots=1,
                             root=tmp_path, permit=held)
    finally:
        held.release()
    assert res.output.strip() == "1"
