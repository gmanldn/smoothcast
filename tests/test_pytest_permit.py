"""The per-host pytest permit plugin (#3271): opt-outs, weight, and real acquire/release."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import pytest_permit as plugin  # noqa: E402
import process_budget  # noqa: E402


def test_skip_reasons():
    assert plugin.skip_reason({}) is None
    assert "CI" in plugin.skip_reason({"CI": "true"})
    assert "CI" in plugin.skip_reason({"GITHUB_ACTIONS": "true"})
    assert "opted out" in plugin.skip_reason({plugin.OPT_OUT: "0"})
    assert "already holds" in plugin.skip_reason({plugin.HELD: "1"})
    assert plugin.skip_reason({plugin.HELD: "0"}) is None
    assert "worker" in plugin.skip_reason({}, worker=True)


@pytest.mark.parametrize("n,slots,expected", [(None, 4, 1), (0, 4, 1), (3, 4, 3),
                                              (8, 2, 2), ("auto", 4, 1), (99, 99, 8)])
def test_weight_follows_worker_count_capped_to_capacity(n, slots, expected):
    assert plugin.weight_for(n, slots) == expected


def test_wait_seconds_rejects_bad_values():
    assert plugin.wait_seconds({plugin.WAIT: "5"}) == 5
    for bad in ("x", "nan", "-1", "inf"):
        assert plugin.wait_seconds({plugin.WAIT: bad}) == plugin.DEFAULT_WAIT


def session(**option):
    return SimpleNamespace(config=SimpleNamespace(option=SimpleNamespace(**option)))


def test_session_takes_and_releases_a_real_permit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.delenv(plugin.OPT_OUT, raising=False)
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)  # may run under CI
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 2)
    plugin._STATE.clear()
    plugin.pytest_sessionstart(session(numprocesses=2))
    assert "waiting for test permit" in capsys.readouterr().err
    assert plugin._STATE["permit"] is not None
    import os
    assert os.environ[plugin.HELD] == "1"
    with pytest.raises(process_budget.BudgetWaitExceeded):  # both slots are taken
        process_budget.acquire(2, 0.2, weight=1)
    plugin.pytest_sessionfinish(None)
    assert plugin.HELD not in os.environ
    process_budget.acquire(2, 0.2, weight=2).release()


def test_held_by_parent_does_not_double_count(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.setenv(plugin.HELD, "1")
    plugin._STATE.clear()
    plugin.pytest_sessionstart(session(numprocesses=4))
    assert "permit" not in plugin._STATE


def test_worker_and_opt_out_never_acquire(monkeypatch):
    monkeypatch.delenv(plugin.HELD, raising=False)
    plugin._STATE.clear()
    worker = session(numprocesses=2)
    worker.config.workerinput = {}
    plugin.pytest_sessionstart(worker)
    monkeypatch.setenv(plugin.OPT_OUT, "0")
    plugin.pytest_sessionstart(session(numprocesses=2))
    assert "permit" not in plugin._STATE


def test_starved_pool_aborts_loudly_not_silently(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.delenv(plugin.OPT_OUT, raising=False)
    monkeypatch.setenv(plugin.WAIT, "0.2")
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 1)
    plugin._STATE.clear()
    with process_budget.acquire(1, 1):
        with pytest.raises(pytest.exit.Exception) as caught:
            plugin.pytest_sessionstart(session(numprocesses=1))
    assert "UNVERIFIED" in str(caught.value) and caught.value.returncode == 3


def test_root_conftest_registers_the_plugin_statically():
    text = (Path(__file__).resolve().parents[1] / "conftest.py").read_text("utf-8")
    assert 'pytest_plugins = ["pytest_permit"]' in text


def test_workers_are_reduced_to_the_granted_weight_and_env_is_restored(tmp_path, monkeypatch, capsys):
    import os
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 1)
    plugin._STATE.clear()
    sess = session(numprocesses=4)
    plugin.pytest_sessionstart(sess)  # must not wait for weight 4 on a 1-slot pool
    assert sess.config.option.numprocesses == 1
    assert "reduced 4 -> 1" in capsys.readouterr().err
    plugin.pytest_sessionfinish(None)
    assert plugin.HELD not in os.environ


def test_previous_held_value_is_restored(tmp_path, monkeypatch):
    import os
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 2)
    plugin._STATE.clear()
    monkeypatch.setenv(plugin.HELD, "0")
    plugin.pytest_sessionstart(session(numprocesses=1))
    assert os.environ[plugin.HELD] == "1"
    plugin.pytest_sessionfinish(None)
    assert os.environ[plugin.HELD] == "0"


# --- micro lane for small serial runs (#3472) -------------------------------------------

linux = pytest.mark.skipif(not Path("/proc/self").is_dir(), reason="micro lane needs Linux /proc")


@pytest.mark.parametrize("args, n, micro", [
    (["tests/test_a.py"], None, True),
    (["tests/test_a.py::test_x", "tests/test_a.py::test_y", "tests/test_b.py", "tests/test_c.py"], 0, True),
    (["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py"], None, False),
    (["tests/test_a.py"], 2, False),            # xdist workers: heavy weight
    (["tests"], None, False),                   # a directory is a suite
    (["tests/test_a.py", "tests"], None, False),
    ([], None, False),                          # testpaths: the whole suite
])
def test_micro_selection(args, n, micro):
    assert plugin.micro_selection(args, n, {}) is micro
    assert plugin.micro_selection(args, n, {plugin.LANE: "heavy"}) is False


def _isolated(tmp_path, monkeypatch, micro_slots):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 1)
    monkeypatch.setattr(process_budget, "micro_slots", lambda *a, **k: micro_slots)
    # The real watchdog samples this xdist worker's own memory and os._exit()s it over the
    # 320 MiB micro cap, which a long-lived worker can pass: "worker crashed" (#3601). Its
    # breach path is tested with an injected exit below; here only record that it started.
    watched: list[int] = []

    def watch(cap_mib, stop, exit=None):
        watched.append(cap_mib)
        stop.wait()

    monkeypatch.setattr(plugin, "_watch", watch)
    plugin._STATE.clear()
    return watched


def _wait_for(predicate, seconds=10.0):
    import time
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def small_session():
    sess = session(numprocesses=None)
    sess.config.args = ["tests/test_a.py"]
    return sess


@linux
def test_small_run_proceeds_on_the_micro_lane_while_the_heavy_pool_is_full(tmp_path, monkeypatch):
    watched = _isolated(tmp_path, monkeypatch, micro_slots=2)
    monkeypatch.setenv(plugin.WAIT, "0.5")
    lane = process_budget.micro_root(tmp_path)
    with process_budget.acquire(1, 0, tmp_path):
        plugin.pytest_sessionstart(small_session())
        assert plugin._STATE["permit"].indices == (1,)  # slot 0 stays free for ship checks
        assert plugin._STATE["stop"] is not None
        _wait_for(lambda: watched == [process_budget.MICRO_MIB])  # the micro run is memory-capped
        process_budget.acquire(2, 0, lane).release()   # a ship check still gets slot 0 at once
        with pytest.raises(process_budget.BudgetWaitExceeded):
            process_budget.acquire(2, 0.2, lane, weight=2)
        plugin.pytest_sessionfinish(None)
    assert "stop" not in plugin._STATE
    process_budget.acquire(2, 0, lane, weight=2).release()


def test_sessions_queue_apart_from_ship_checks(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch, micro_slots=2)
    lane = process_budget.micro_root(tmp_path)
    lane.mkdir(parents=True)
    process_budget._Ticket(lane)  # a queued ship check is not ahead of a session
    process_budget.acquire_micro_session(1, tmp_path).release()
    process_budget._Ticket(lane / "sessions")  # and a queued session is not ahead of a check
    process_budget.acquire(2, 1, lane).release()


def test_a_one_slot_micro_lane_is_left_to_ship_checks(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch, micro_slots=1)
    assert process_budget.acquire_micro_session(1, tmp_path) is None
    monkeypatch.setenv(plugin.WAIT, "0.2")
    with process_budget.acquire(1, 0, tmp_path):  # so a small run waits for a heavy permit
        with pytest.raises(pytest.exit.Exception) as caught:
            plugin.pytest_sessionstart(small_session())
    assert "UNVERIFIED" in str(caught.value) and caught.value.returncode == 3


def test_browser_smoke_runs_stay_heavy():
    assert plugin.micro_selection(["tests/test_a.py"], None, {"SMOOTHCAST_BROWSER_SMOKE": "1"}) is False


@linux
def test_busy_micro_and_heavy_pools_abort_unverified_without_a_second_long_wait(tmp_path, monkeypatch):
    import time
    _isolated(tmp_path, monkeypatch, micro_slots=2)
    monkeypatch.setenv(plugin.WAIT, "0.3")
    lane = process_budget.micro_root(tmp_path)
    with process_budget.acquire(1, 0, tmp_path), process_budget.acquire(2, 0, lane, weight=2):
        started = time.monotonic()
        with pytest.raises(pytest.exit.Exception) as caught:
            plugin.pytest_sessionstart(small_session())
    assert caught.value.returncode == 3 and time.monotonic() - started < 5


@linux
def test_descendants_lists_children_and_grandchildren_only():
    import subprocess
    code = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);time.sleep(30)"
    child = subprocess.Popen([sys.executable, "-c", code])
    try:
        import time
        for _ in range(100):
            found = plugin._descendants(child.pid)
            if found:
                break
            time.sleep(0.1)
        assert len(found) == 1 and child.pid not in found
        assert child.pid in plugin._descendants(os.getpid())
    finally:
        for pid in plugin._descendants(child.pid):
            os.kill(pid, 9)
        child.kill()
        child.wait(10)


class _Capman:
    suspended = False

    def suspend_global_capture(self, in_=False):
        _Capman.suspended = True


@linux
def test_over_cap_run_is_stopped_unverified_with_its_children_killed(capsys, monkeypatch):
    import subprocess
    import threading
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(plugin, "_descendants", lambda root: [child.pid])  # never the runner's others
    monkeypatch.setitem(plugin._STATE, "capman", _Capman())
    try:
        exits = []
        stop = threading.Event()
        watcher = threading.Thread(target=plugin._watch, args=(1, stop, exits.append), daemon=True)
        watcher.start()  # this test process alone is far above 1 MiB
        watcher.join(10)
        assert exits == [3]
        assert child.wait(10) == -9
        assert _Capman.suspended  # capture is lifted so the terminal sees the reason
        assert "UNVERIFIED" in capsys.readouterr().err
    finally:
        if child.poll() is None:
            child.kill()
