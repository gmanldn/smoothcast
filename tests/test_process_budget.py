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
    assert pb.default_slots(available_mib=10**6, cpus=1) == 1   # CPU pressure alone also caps
    assert pb.default_slots(available_mib=10**6, cpus=3) == 1
    assert pb.default_slots(available_mib=10**6, cpus=4) == 2   # one heavy run per two CPUs (#7361)
    assert pb.default_slots(available_mib=10**6, cpus=8) == 4
    assert pb.default_slots(available_mib=pb.WORKER_MIB, cpus=8) == 1   # memory still caps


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
        with pytest.raises(pb.BudgetWaitExceeded):
            pb.acquire(slots=1, wait=0.3, root=tmp_path)
    finally:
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


# --- micro lane (#3444) ---------------------------------------------------------------

linux = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="micro lane needs Linux /proc")
_ALLOC = "import time;x=bytearray({mib}*2**20);x[::4096]=b'1'*len(x[::4096]);time.sleep({secs})"


def _with_proc(monkeypatch, present: bool) -> None:
    """Pin whether /proc exists, so the lane arithmetic is tested on every OS (#3607)."""
    real = os.path.isdir
    monkeypatch.setattr(pb.os.path, "isdir",
                        lambda path: present if path == "/proc/self" else real(path))


def test_micro_slots_need_memory_above_the_heavy_reserve_and_have_no_floor(monkeypatch):
    _with_proc(monkeypatch, True)
    assert pb.micro_slots(available_mib=pb.MICRO_RESERVE_MIB + pb.MICRO_MIB - 1, cpus=64) == 0
    assert pb.micro_slots(available_mib=0, cpus=64) == 0
    assert pb.micro_slots(available_mib=pb.MICRO_RESERVE_MIB + 2 * pb.MICRO_MIB, cpus=64) == 2
    assert pb.micro_slots(available_mib=10**6, cpus=64) == pb.MICRO_MAX
    assert pb.micro_slots(available_mib=10**6, cpus=1) == 1
    assert pb.micro_slots(available_mib=10**6, cpus=4) == 2   # half the CPUs (#5680)


def test_default_root_ignores_tmpdir_and_a_swapped_home(monkeypatch, tmp_path):
    """Sessions with different TMPDIR or HOME must share one pool (#5680)."""
    monkeypatch.delenv("SMOOTHCAST_PROCESS_BUDGET_DIR", raising=False)
    first = pb.default_root()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert pb.default_root() == first
    assert first.is_absolute() and tmp_path not in first.parents
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path / "chosen"))
    assert pb.default_root() == tmp_path / "chosen"


def test_micro_lane_is_unavailable_without_proc_or_meminfo(monkeypatch):
    monkeypatch.setattr(pb, "_mem_available_mib", lambda: None)
    assert pb.micro_slots(cpus=8) == 0
    monkeypatch.setattr(pb.os.path, "isdir", lambda path: False)
    assert pb.micro_slots(available_mib=10**6, cpus=8) == 0


@pytest.mark.parametrize("cmd, eligible", [
    ([sys.executable, "-m", "compileall", "-q", "a.py"], True),
    (["nice", "-n", "19", "ionice", "-c", "3", "ruff", "check", "a.py"], True),
    ([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_a.py"], True),
    ([sys.executable, "-m", "pytest", "-q", "tests/a.py", "tests/b.py::t", "tests/c.py"], True),
    ([sys.executable, "-m", "pytest", "-q", "tests/a.py", "tests/b.py", "tests/c.py", "tests/d.py"], False),
    ([sys.executable, "-m", "pytest", "-q", "-n", "2", "tests/a.py"], False),
    ([sys.executable, "-m", "pytest", "-q", "tests"], False),       # a directory is the whole suite
    (["mypy"], False),
    (["ruff", "format", "a.py"], False),
    ([sys.executable, "-c", "print(1)"], False),
])
def test_micro_eligibility(cmd, eligible):
    assert pb.micro_eligible(cmd) is eligible


@linux
def test_tree_rss_charges_descendants_that_left_the_session(tmp_path):
    marker = tmp_path / "ready"
    code = ("import subprocess,sys,time;"
            f"subprocess.Popen([sys.executable,'-c',{_ALLOC.format(mib=120, secs=30)!r}],start_new_session=True);"
            f"time.sleep(2);open({str(marker)!r},'w').close();time.sleep(30)")
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    try:
        for _ in range(100):
            if marker.exists():
                break
            time.sleep(0.1)
        assert pb._tree_rss_mib(proc.pid) >= 120
    finally:
        pb._kill_group(proc)
        for pid in [int(p) for p in os.listdir("/proc") if p.isdigit()]:
            try:
                with open(f"/proc/{pid}/stat") as handle:
                    if int(handle.read().rsplit(")", 1)[1].split()[1]) == proc.pid:
                        os.kill(pid, 9)
            except (OSError, ValueError):
                pass
        proc.wait(5)


@linux
def test_memory_cap_kills_the_tree_and_is_never_a_pass_or_a_failure(tmp_path):
    held = pb.acquire(1, 0, tmp_path)
    try:
        result = pb.run_bounded([sys.executable, "-c", _ALLOC.format(mib=150, secs=30)], timeout=60,
                                permit=held, rss_cap_mib=60)
    finally:
        held.release()
    assert result.status == "memory-cap" and result.returncode is None
    assert "exceeded 60 MiB" in result.output


@linux
def test_micro_run_proceeds_while_every_heavy_slot_is_held(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "tiny_slots", lambda *a, **k: 0)  # exercise the micro path itself
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 2)
    with pb.acquire(1, 0, tmp_path):
        pb._Ticket(tmp_path)  # a queued heavy waiter must not put micro work behind it
        started = time.monotonic()
        result = pb.run_micro([sys.executable, "-m", "compileall", "-q", __file__], timeout=60,
                              wait=5, root=tmp_path, slots=1)
    assert result.status == "ok" and time.monotonic() - started < 30


@linux
def test_over_cap_micro_run_is_rerun_under_a_heavy_permit(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 1)
    monkeypatch.setattr(pb, "MICRO_MIB", 60)
    monkeypatch.setattr(pb, "micro_eligible", lambda cmd: True)
    cmd = [sys.executable, "-c", _ALLOC.format(mib=150, secs=2)]
    assert pb.run_micro(cmd, timeout=60, wait=5, root=tmp_path, slots=1).status == "ok"
    with pb.acquire(1, 0, tmp_path):  # heavy lane busy: the over-cap run is UNVERIFIED, not a pass
        assert pb.run_micro(cmd, timeout=60, wait=0.3, root=tmp_path, slots=1).status == "budget-wait"


def test_no_micro_capacity_falls_back_to_the_heavy_permit_not_to_no_permit(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "tiny_slots", lambda *a, **k: 0)  # exercise the micro path itself
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 0)
    cmd = [sys.executable, "-m", "compileall", "-q", __file__]
    with pb.acquire(1, 0, tmp_path):
        assert pb.run_micro(cmd, timeout=30, wait=0.3, root=tmp_path, slots=1).status == "budget-wait"
    assert pb.run_micro(cmd, timeout=30, wait=5, root=tmp_path, slots=1).status == "ok"


def test_unavailable_rss_accounting_refuses_capped_child_before_spawn(tmp_path, monkeypatch):
    _with_proc(monkeypatch, False)

    def unexpected_spawn(*args, **kwargs):
        pytest.fail("capped child must not launch without RSS accounting")

    monkeypatch.setattr(pb.subprocess, "Popen", unexpected_spawn)
    with pb.acquire(1, 0, tmp_path) as permit:
        result = pb.run_bounded([sys.executable, "-c", "pass"], timeout=1,
                                permit=permit, rss_cap_mib=pb.MICRO_MIB)
        assert result.status == "memory-cap" and result.returncode is None
        assert "not started" in result.output


def test_stale_small_lane_capacity_falls_back_to_heavy_permit(tmp_path, monkeypatch):
    _with_proc(monkeypatch, False)
    monkeypatch.setattr(pb, "tiny_slots", lambda *a, **k: 1)
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 1)
    cmd = [sys.executable, "-m", "compileall", "-q", str(tmp_path)]
    with pb.acquire(1, 0, tmp_path):
        result = pb.run_micro(cmd, timeout=10, wait=0.1, root=tmp_path, slots=1)
        assert result.status == "budget-wait"
    assert pb.run_micro(cmd, timeout=10, wait=1, root=tmp_path, slots=1).status == "ok"


def test_lost_rss_accounting_mid_run_kills_the_capped_child_never_a_pass(tmp_path, monkeypatch):
    _with_proc(monkeypatch, True)

    def unavailable(pid):
        raise OSError("procfs vanished")

    monkeypatch.setattr(pb, "_tree_rss_mib", unavailable)
    cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
    with pb.acquire(1, 0, tmp_path) as permit:
        started = time.monotonic()
        result = pb.run_bounded(cmd, timeout=30, permit=permit, rss_cap_mib=pb.MICRO_MIB)
        assert time.monotonic() - started < 20  # the child is killed, not awaited
    assert result.status == "memory-cap" and result.returncode is None
    assert "accounting unavailable mid-run" in result.output


def test_busy_micro_lane_tries_a_free_heavy_slot_once(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "tiny_slots", lambda *a, **k: 0)  # exercise the micro path itself
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 1)
    cmd = [sys.executable, "-m", "compileall", "-q", __file__]
    with pb.acquire(1, 0, pb.micro_root(tmp_path)):
        assert pb.run_micro(cmd, timeout=30, wait=0.3, root=tmp_path, slots=1).status == "ok"
        with pb.acquire(1, 0, tmp_path):
            assert pb.run_micro(cmd, timeout=30, wait=0.3, root=tmp_path, slots=1).status == "budget-wait"


# --- tiny lane for compile/ruff (#3533) --------------------------------------------------

def test_tiny_slots_need_memory_above_the_heavy_reserve_and_have_no_floor(monkeypatch):
    _with_proc(monkeypatch, True)
    assert pb.tiny_slots(available_mib=pb.MICRO_RESERVE_MIB + pb.TINY_MIB - 1, cpus=64) == 0
    assert pb.tiny_slots(available_mib=pb.MICRO_RESERVE_MIB + 3 * pb.TINY_MIB, cpus=64) == 3
    assert pb.tiny_slots(available_mib=10**6, cpus=64) == pb.TINY_MAX
    assert pb.tiny_slots(available_mib=10**6, cpus=1) == 1


def test_without_proc_both_small_lanes_are_unavailable_and_runs_fall_back(monkeypatch):
    # macOS/Windows: no per-process cap can be enforced, so no micro or tiny lane; the
    # heavy pool still sizes itself (never below one slot) without /proc/meminfo.
    _with_proc(monkeypatch, False)
    assert pb.micro_slots(available_mib=10**6, cpus=64) == 0
    assert pb.tiny_slots(available_mib=10**6, cpus=64) == 0
    assert pb.default_slots(cpus=8) >= 1


@pytest.mark.parametrize("cmd, eligible", [
    ([sys.executable, "-m", "compileall", "-q", "a.py"], True),
    (["nice", "-n", "19", "ionice", "-c", "3", "ruff", "check", "a.py"], True),
    ([sys.executable, "-m", "pytest", "-q", "tests/test_a.py"], False),
    (["ruff", "format", "a.py"], False),
    ([sys.executable, "-c", "import compileall"], False),
    ([sys.executable, "scripts/ci/weak_test_delta.py", "--base", "a"], True),
    ([sys.executable, "scripts/ci/pr_ratchets.py", "--base", "a"], False),
])
def test_tiny_eligibility_is_compile_and_ruff_only(cmd, eligible):
    assert pb.tiny_eligible(cmd) is eligible


@linux
def test_compile_proceeds_while_every_micro_and_heavy_slot_is_held(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 1)
    monkeypatch.setattr(pb, "tiny_slots", lambda *a, **k: 1)
    cmd = [sys.executable, "-m", "compileall", "-q", __file__]
    with pb.acquire(1, 0, tmp_path), pb.acquire(1, 0, pb.micro_root(tmp_path)):
        assert pb.run_micro(cmd, timeout=30, wait=0.3, root=tmp_path, slots=1).status == "ok"
        pytest_cmd = [sys.executable, "-m", "pytest", "-q", "tests/test_a.py"]  # not tiny: still waits
        assert pb.run_micro(pytest_cmd, timeout=30, wait=0.3, root=tmp_path, slots=1).status == "budget-wait"


@linux
def test_over_cap_tiny_run_continues_on_the_micro_path_never_a_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "tiny_slots", lambda *a, **k: 1)
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 1)
    monkeypatch.setattr(pb, "TINY_MIB", 40)
    monkeypatch.setattr(pb, "tiny_eligible", lambda cmd: True)
    monkeypatch.setattr(pb, "micro_eligible", lambda cmd: True)
    cmd = [sys.executable, "-c", _ALLOC.format(mib=120, secs=2)]
    assert pb.run_micro(cmd, timeout=60, wait=5, root=tmp_path, slots=1).status == "ok"
    with pb.acquire(1, 0, tmp_path), pb.acquire(1, 0, pb.micro_root(tmp_path)):
        assert pb.run_micro(cmd, timeout=60, wait=0.3, root=tmp_path, slots=1).status == "budget-wait"


def test_busy_tiny_lane_falls_through_without_a_second_full_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, "tiny_slots", lambda *a, **k: 1)
    monkeypatch.setattr(pb, "micro_slots", lambda *a, **k: 1)
    cmd = [sys.executable, "-m", "compileall", "-q", __file__]
    with pb.acquire(1, 0, pb.tiny_root(tmp_path)), pb.acquire(1, 0, pb.micro_root(tmp_path)), \
            pb.acquire(1, 0, tmp_path):
        started = time.monotonic()
        assert pb.run_micro(cmd, timeout=30, wait=1.0, root=tmp_path, slots=1).status == "budget-wait"
        assert time.monotonic() - started < 2.5
    assert pb.run_micro(cmd, timeout=30, wait=1.0, root=tmp_path, slots=1).status == "ok"


def _reaper_wins_the_create_lock_window(monkeypatch, *, keep_lock: bool):
    """Run a concurrent is_head()'s reaping on a ticket between its open() and its lock (#3598)."""
    real = pb._try_lock
    raced: list = []

    def racing(handle):
        name = Path(handle.name).name
        if name.startswith("q-") and not raced:
            probe = open(handle.name, "a+b")  # what is_head() does to an unlocked q-* file
            assert real(probe)
            os.unlink(handle.name)
            raced.append(probe)
            if not keep_lock:
                pb._unlock(probe)
        return real(handle)

    monkeypatch.setattr(pb, "_try_lock", racing)
    return raced


@pytest.mark.parametrize("keep_lock", [True, False], ids=["reaper-holds-lock", "reaper-already-unlinked"])
def test_a_ticket_reaped_before_its_creator_locks_it_is_replaced(tmp_path, monkeypatch, keep_lock):
    if pb._WINDOWS_TICKETS:
        # On Windows a reaper must not even inspect the name before the
        # creator finishes locking it. Exercise actual competing threads
        # rather than attempting an impossible unlink of an open handle.
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        later = pb._Ticket(tmp_path)
        early = tmp_path / "q-00000000000000000001-1-creator"
        blocked = Event()
        real = pb._try_lock

        def observe(handle):
            acquired = real(handle)
            if Path(handle.name).name == ".queue-namespace.lock" and not acquired:
                blocked.set()
            return acquired

        monkeypatch.setattr(pb, "_try_lock", observe)
        creator = None
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with pb._ticket_namespace(tmp_path):
                    creator = open(early, "a+b")
                    result = pool.submit(later.is_head, tmp_path)
                    assert blocked.wait(5), "reaper did not contend on namespace"
                    assert not result.done() and early.exists()
                    if keep_lock:
                        assert real(creator)
                    else:
                        creator.close()  # creator died before acquiring its ticket
                assert result.result(timeout=5) is (not keep_lock)
            if keep_lock:
                assert early.exists()
                pb._unlock(creator)
                assert later.is_head(tmp_path)
            assert not early.exists()
        finally:
            if creator is not None and not creator.closed:
                creator.close()
            later.drop()
        assert not list(tmp_path.glob("q-*"))
        return

    raced = _reaper_wins_the_create_lock_window(monkeypatch, keep_lock=keep_lock)
    ticket = pb._Ticket(tmp_path)  # was: OSError "cannot lock ticket", or a queue spot on an unlinked file
    try:
        assert raced, "the race was not exercised"
        assert ticket.path.exists() and [p for p in tmp_path.glob("q-*")] == [ticket.path]
        probe = open(ticket.path, "a+b")
        assert not pb._try_lock(probe), "the ticket a waiter queues on must be locked"
        probe.close()
        assert ticket.is_head(tmp_path)
    finally:
        ticket.drop()
        if keep_lock:
            pb._unlock(raced[0])


def test_concurrent_tickets_never_fail_or_queue_on_a_reaped_file(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    def take(_):
        with pb.acquire(slots=1, wait=60, root=tmp_path):
            pass

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(take, range(200)))
    assert not list(tmp_path.glob("q-*"))


def test_windows_ticket_namespace_closes_handles_before_removing_names(tmp_path, monkeypatch):
    # Also run the Windows lifecycle on POSIX; the native Windows lane supplies
    # the real mandatory sharing semantics. Both paths use actual OS locks.
    monkeypatch.setattr(pb, "_WINDOWS_TICKETS", True)
    stale = tmp_path / "q-00000000000000000001-1-stale"
    stale.write_bytes(b"")
    with pb.acquire(1, 1, tmp_path):
        assert not list(tmp_path.glob("q-*"))
        with pytest.raises(pb.BudgetWaitExceeded):
            pb.acquire(1, 0.05, tmp_path)
        assert not list(tmp_path.glob("q-*"))
    assert not list(tmp_path.glob("q-*"))
    pb.acquire(1, 1, tmp_path).release()
    assert not list(tmp_path.glob("q-*"))

def test_local_release_between_check_and_wait_is_not_lost(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    # The only way to finish before the deadline is to observe the local
    # release. A long polling interval is deliberate, not a speed assertion.
    monkeypatch.setattr(pb, "POLL_SECONDS", 60)
    first = pb.acquire(1, 0, tmp_path)
    reached_wait = threading.Event()
    allow_wait = threading.Event()
    original = pb._wait_local_change

    def controlled_wait(generation, timeout):
        reached_wait.set()
        assert allow_wait.wait(5)
        return original(generation, timeout)

    monkeypatch.setattr(pb, "_wait_local_change", controlled_wait)

    def reserve():
        with pb.acquire(1, 10, tmp_path) as permit:
            return permit.index

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reserve)
        try:
            assert reached_wait.wait(5)
            assert not future.done()
            first.release()
            allow_wait.set()
            assert future.result(timeout=5) == 0
        finally:
            first.release()
            allow_wait.set()
    assert not list(tmp_path.glob("q-*"))


def test_partial_weighted_rollback_does_not_self_wake(tmp_path):
    held = pb.acquire(2, 0, tmp_path)
    ticket = pb._Ticket(tmp_path)
    try:
        before = pb._local_snapshot()
        with pytest.raises(pb.BudgetWaitExceeded):
            pb._acquire_in_order(ticket, 2, 2, time.monotonic(), tmp_path)
        assert pb._local_snapshot() == before
    finally:
        ticket.drop()
        held.release()
    with pb.acquire(2, 0, tmp_path, weight=2):
        pass


@posix
def test_a_grace_lets_the_run_clean_up_before_the_kill_and_still_ends_a_stubborn_one(tmp_path):
    left = tmp_path / "left"
    polite = ("import pathlib,signal,sys,time;p=pathlib.Path(sys.argv[1]);"
              "signal.signal(signal.SIGTERM,lambda *_:sys.exit(1));p.touch();\n"
              "try: time.sleep(60)\nfinally: p.unlink()")
    result = pb.run_bounded([sys.executable, "-c", polite, str(left)],
                            timeout=5, wait=5, slots=1, root=tmp_path / "permits", grace=20)
    assert result.status == "timeout" and not left.exists()

    stubborn = ("import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                "print('ready',flush=True);time.sleep(60)")
    began = time.monotonic()
    result = pb.run_bounded([sys.executable, "-c", stubborn],
                            timeout=2, wait=5, slots=1, root=tmp_path / "permits", grace=0.2)
    assert result.status == "timeout" and "ready" in result.output
    assert time.monotonic() - began < 30
