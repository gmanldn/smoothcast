"""The per-host pytest permit plugin (#3271): opt-outs, weight, and real acquire/release."""
import os
import time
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
    # The opt-out is conditional on host capacity. CI load is not a fixture.
    assert "opted out" in plugin.skip_reason({plugin.OPT_OUT: "0"}, load=1.0, mem_mib=4000)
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


def test_an_agent_session_fails_fast_unless_told_otherwise():
    assert plugin.wait_seconds({"CLAUDECODE": "1"}) == plugin.AGENT_WAIT
    assert plugin.AGENT_WAIT >= 3600  # agents queue fairly instead of timing out (#7431)
    assert plugin.wait_seconds({"CLAUDECODE": "1", plugin.WAIT: "300"}) == 300
    assert plugin.wait_seconds({"CLAUDECODE": "1", plugin.WAIT: "nan"}) == plugin.AGENT_WAIT
    assert plugin.wait_seconds({"CLAUDECODE": "0"}) == plugin.DEFAULT_WAIT
    assert plugin.wait_seconds({}) == plugin.DEFAULT_WAIT


def test_busy_report_names_the_oldest_pytest_controllers_and_skips_workers(tmp_path):
    def fake(pid, cmd):
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes("\0".join(cmd).encode())
    fake(11, ["python3", "-m", "pytest", "-q", "-n", "3", "tests"])
    fake(12, ["[pytest-xdist running] tests/test_x.py"])
    fake(13, ["bash", "-c", "python3 -m pytest tests"])
    fake(14, ["timeout", "580", "python3", "-m", "pytest", "tests/a.py"])
    fake(15, ["/usr/bin/bash", "-c", "source x; python3 -m pytest tests"])
    (tmp_path / "self").mkdir()
    report = plugin.busy_report(proc=str(tmp_path))
    assert "pid 15" not in report
    assert "pid 11" in report and "-m pytest -q -n 3" in report
    assert "pid 12" not in report and "pid 13" not in report and "pid 14" not in report


def test_busy_report_is_empty_where_proc_is_missing(tmp_path):
    assert plugin.busy_report(proc=str(tmp_path / "absent")) == ""


def test_unverified_message_is_actionable_and_never_a_pass():
    msg = plugin.unverified_message(90, "no 1 free permit(s)", "58m pid 1: python3 -m pytest -n 3 tests")
    assert msg.startswith("UNVERIFIED:") and "Held by: 58m pid 1" in msg and "ship the change" in msg
    assert "Held by" not in plugin.unverified_message(90, "x", "")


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
    monkeypatch.setattr(plugin, "overload_reason", lambda *a, **k: None)  # a busy host ignores the opt-out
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
    # The suite's own lane settings would send the small session to the full heavy pool, where
    # pytest.exit() ends the whole run (or this xdist worker) instead of failing one test.
    monkeypatch.delenv("SMOOTHCAST_BROWSER_SMOKE", raising=False)
    monkeypatch.delenv(plugin.LANE, raising=False)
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


# --- host gate for the opt-out (#3271 efficiency follow-up): fake load/meminfo, no real overload ---

def test_opt_out_is_honoured_on_a_healthy_host():
    reason = plugin.skip_reason({plugin.OPT_OUT: "0"}, load=1.0, mem_mib=4000)
    assert "opted out" in reason


@pytest.mark.parametrize("load,mem,needle", [(16.5, 4000, "load1"), (1.0, 500, "MemAvailable")])
def test_opt_out_is_ignored_when_the_host_is_overloaded(load, mem, needle):
    plugin._STATE.clear()
    assert plugin.skip_reason({plugin.OPT_OUT: "0"}, load=load, mem_mib=mem) is None
    assert needle in plugin._STATE.pop("gate_note")


def test_gate_thresholds_are_tunable_and_can_be_disabled():
    env = {plugin.GATE_LOAD: "30", plugin.GATE_MEM: "100"}
    assert plugin.overload_reason(env, load=24.6, mem_mib=214) is None
    assert plugin.overload_reason({plugin.GATE_LOAD: "5"}, load=6, mem_mib=4000)
    assert plugin.overload_reason({plugin.GATE: "0"}, load=99, mem_mib=1) is None
    assert plugin.overload_reason({plugin.GATE_LOAD: "bad"}, load=17, mem_mib=4000)  # default 16
    assert plugin.overload_reason({}, load=None, mem_mib=None) is None or isinstance(
        plugin.overload_reason({}, load=None, mem_mib=None), str)  # measured live: never raises


def test_nested_runs_and_ci_are_never_gated():
    busy = dict(load=99.0, mem_mib=1)
    assert "already holds" in plugin.skip_reason({plugin.HELD: "1", plugin.OPT_OUT: "0"}, **busy)
    assert "already holds" in plugin.skip_reason({plugin.HELD: "1"}, **busy)
    assert "CI" in plugin.skip_reason({"CI": "1", plugin.OPT_OUT: "0"}, **busy)
    assert plugin.skip_reason({}, **busy) is None


def test_overloaded_opt_out_run_takes_a_permit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv(plugin.OPT_OUT, "0")
    monkeypatch.setattr(plugin, "_load1", lambda: 24.6)
    monkeypatch.setattr(process_budget, "_mem_available_mib", lambda: 214)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 2)
    plugin._STATE.clear()
    plugin.pytest_sessionstart(session(numprocesses=None))
    err = capsys.readouterr().err
    assert "host overloaded" in err and "taking a permit" in err
    assert plugin._STATE["permit"] is not None
    plugin.pytest_sessionfinish(None)


# --- memory-aware weight ---

def test_daemon_files_are_detected_and_weigh_more(tmp_path, monkeypatch):
    (tmp_path / "test_plain.py").write_text("def test_a():\n    assert 1\n")
    (tmp_path / "test_daemon.py").write_text("import sc_core" + "_daemon\n")
    assert plugin.daemon_files(["test_plain.py", "test_daemon.py::t", "tests"], tmp_path) == ["test_daemon.py"]
    assert plugin.daemon_files(["missing.py"], tmp_path) == []
    (tmp_path / "test_declared.py").write_text("# pytest-lane: heavy\ndef test_a():\n    assert 1\n")
    assert plugin.daemon_files(["test_declared.py"], tmp_path) == ["test_declared.py"]
    assert plugin.daemon_extra({}) == 1
    assert plugin.daemon_extra({plugin.DAEMON_WEIGHT: "3"}) == 3
    assert plugin.daemon_extra({plugin.DAEMON_WEIGHT: "x"}) == 1


def test_daemon_run_takes_a_heavier_permit_and_not_the_micro_lane(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_PROCESS_BUDGET_DIR", str(tmp_path / "b"))
    monkeypatch.delenv(plugin.HELD, raising=False)
    monkeypatch.setattr(plugin, "skip_reason", lambda *a, **k: None)
    monkeypatch.setattr(plugin, "run_identity", lambda *a, **k: None)
    monkeypatch.setattr(process_budget, "default_slots", lambda *a, **k: 2)
    (tmp_path / "test_daemon.py").write_text("import sc_core" + "_daemon\n")
    config = SimpleNamespace(option=SimpleNamespace(numprocesses=None), args=["test_daemon.py"],
                             rootpath=tmp_path)
    plugin._STATE.clear()
    plugin.pytest_sessionstart(SimpleNamespace(config=config))
    try:
        with pytest.raises(process_budget.BudgetWaitExceeded):  # weight 2 of 2: nothing left
            process_budget.acquire(2, 0.2, weight=1)
    finally:
        plugin.pytest_sessionfinish(None)


# --- identical-run serialization ---

def test_identical_runs_are_serialized_and_second_reports_already_running(tmp_path):
    said = []
    first = plugin.serialize_identical("k1", 1, tmp_path)
    assert first is not None
    second = plugin.serialize_identical("k1", 0.05, tmp_path, sleep=lambda s: time.sleep(0.01),
                                        say=said.append)
    assert second is None and "already running" in said[0]
    other = plugin.serialize_identical("k2", 1, tmp_path)  # different run: not blocked
    assert other is not None
    first.close()
    again = plugin.serialize_identical("k1", 1, tmp_path)  # released: next caller proceeds
    assert again is not None
    for handle in (other, again):
        handle.close()


def test_run_identity_tracks_head_diff_and_arguments(tmp_path):
    import subprocess
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
    base = plugin.run_identity(["tests/a.py"], tmp_path)
    assert base == plugin.run_identity(["tests/a.py"], tmp_path)
    assert base != plugin.run_identity(["tests/b.py"], tmp_path)
    (tmp_path / "new.txt").write_text("x")
    assert base != plugin.run_identity(["tests/a.py"], tmp_path)  # uncommitted work differs
    assert plugin.run_identity(["a"], tmp_path / "nope") is None  # not a checkout: no dedupe


@pytest.mark.skipif(os.name != "posix", reason="Windows cannot unlink open lock files")
def test_serialize_identical_prunes_stale_unheld_locks_only(tmp_path):
    old = time.time() - 2 * plugin.IDENTICAL_STALE_SECONDS
    stale = tmp_path / "identical-stale.lock"
    held = tmp_path / "identical-held.lock"
    fresh = tmp_path / "identical-fresh.lock"
    for path in (stale, held, fresh):
        path.write_text("1")
    for path in (stale, held):
        os.utime(path, (old, old))
    live = plugin.serialize_identical("held", 1, tmp_path)  # a running identical run owns this lock
    os.utime(held, (old, old))
    mine = plugin.serialize_identical("mine", 1, tmp_path)
    assert not stale.exists()
    assert held.exists() and fresh.exists()
    assert (tmp_path / "identical-mine.lock").exists()
    live.close()
    mine.close()


FAKE_DDTRACE = """import os, secrets, tempfile
from types import SimpleNamespace
queue = None
if os.environ.get("DD_REMOTE_CONFIGURATION_ENABLED", "true") != "false":
    queue = SimpleNamespace(filename=os.path.join(tempfile.gettempdir(), secrets.token_hex(8)))
    open(queue.filename, "w").close()
config = SimpleNamespace(_extra_services_queue=queue)
"""


def test_a_run_and_its_children_leave_no_ddtrace_file_in_the_temp_folder(tmp_path):
    """ddtrace autoloads into every pytest and never deletes its shared file (#10551)."""
    import subprocess
    lib, work, scratch = tmp_path / "lib", tmp_path / "work", tmp_path / "scratch"
    package, info = lib / "ddtrace" / "internal" / "settings", lib / "ddtrace-0.dist-info"
    for folder in (package, info, work, scratch):
        folder.mkdir(parents=True)
    for folder in (lib / "ddtrace", lib / "ddtrace" / "internal", package):
        (folder / "__init__.py").touch()
    (package / "_config.py").write_text(FAKE_DDTRACE)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: ddtrace\nVersion: 0\n")
    (info / "entry_points.txt").write_text("[pytest11]\nddtrace = ddtrace.internal.settings._config\n")
    root = Path(__file__).resolve().parents[1]
    (work / "conftest.py").write_text((root / "conftest.py").read_text("utf-8").replace(
        "Path(__file__).resolve().parent", f"Path({str(root)!r})"))
    (work / "test_child.py").write_text(
        "import subprocess, sys\n\n\ndef test_child():\n"
        "    assert 'ddtrace.internal.settings._config' in sys.modules\n"
        "    subprocess.run([sys.executable, '-c', 'import ddtrace.internal.settings._config'], check=True)\n")
    env = {**os.environ, "TMPDIR": str(scratch), "TEMP": str(scratch), "TMP": str(scratch),
           "SMOOTHCAST_TMPDIR": str(scratch), plugin.HELD: "1",
           "PYTHONPATH": os.pathsep.join([str(lib), str(Path(pytest.__file__).resolve().parents[1])])}
    env.pop("DD_REMOTE_CONFIGURATION_ENABLED", None)
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_child.py"],
                          cwd=work, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert [p.name for p in scratch.iterdir() if p.is_file()] == []


def test_a_missing_or_different_ddtrace_is_left_alone(monkeypatch):
    name = "ddtrace.internal.settings._config"
    monkeypatch.delitem(sys.modules, name, raising=False)
    plugin.drop_ddtrace_file()
    odd = SimpleNamespace(config=SimpleNamespace(_extra_services_queue=None))
    monkeypatch.setitem(sys.modules, name, odd)
    plugin.drop_ddtrace_file()
    assert odd.config._extra_services_queue is None
