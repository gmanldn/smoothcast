"""#464: the soak harness - verdict logic, a real smoke run, and injected leaks it must catch."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import soak


def _child_test_env():
    """Keep the isolated HOME while preserving this interpreter's test imports."""
    env = os.environ.copy()
    required = [str(ROOT / "src"), str(ROOT / "scripts"), str(Path(__file__).resolve().parent),
                str(Path(pytest.__file__).resolve().parent.parent)]
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(
        [*required, *(env.get("PYTHONPATH", "").split(os.pathsep))]))
    return env


def make(threads=2, fds=10, rss=40_000, maps=None, n=12):
    base = {"sessions": 31, "participants": 31, "dormant": 0, "votes": 4, "events": 200,
            "command_cache": 2, "attempts": 1, "lockouts": 0, "limiter": 100, "screens": 0,
            "uploads": 5}
    return [{"cycle": i * 10, "threads": threads, "fds": fds, "rss_kb": rss, "files": 5,
             "maps": {**base, **(maps or {})}} for i in range(1, n + 1)]


def series(**changes):
    """Samples where each named metric follows ``f(i)``; maps via ``maps=...``."""
    samples = make()
    for i, sample in enumerate(samples):
        for key, fn in changes.items():
            if key == "maps":
                sample["maps"].update({m: f(i) for m, f in fn.items()})
            else:
                sample[key] = fn(i)
    return samples


# --- verdict logic (pure) -------------------------------------------------
def test_flat_series_passes():
    result = soak.verdict(make())
    assert result["verdict"] == "pass" and result["failures"] == [] and result["warnings"] == []


def test_thread_or_fd_growth_after_warmup_fails_but_warmup_growth_is_ignored():
    assert soak.verdict(series(threads=lambda i: 2 + i))["verdict"] == "fail"
    assert "fds grew" in soak.verdict(series(fds=lambda i: 10 + i))["failures"][0]
    warm = series(threads=lambda i: 2 if i >= 3 else 1 + i)            # settles in the first 20-25%
    assert soak.verdict(warm)["verdict"] == "pass"


def test_bounded_maps_may_fill_up_to_their_cap_but_never_beyond_it():
    filling = series(maps={"limiter": lambda i: 40 * (i + 1)})          # 40 -> 480, cap 512
    assert soak.verdict(filling)["verdict"] == "pass"
    over = series(maps={"limiter": lambda i: 100 + 60 * i})             # reaches 760
    result = soak.verdict(over)
    assert result["verdict"] == "fail" and "map limiter reached" in result["failures"][0]
    assert soak.verdict(series(maps={"limiter": lambda i: 100 + 60 * i}), caps={"limiter": 10_000})["verdict"] == "pass"


def test_unknown_uncapped_maps_must_not_grow_but_upload_retention_only_warns():
    result = soak.verdict(series(maps={"mystery": lambda i: i}))
    assert result["verdict"] == "fail" and "uncapped map mystery" in result["failures"][0]
    ok = soak.verdict(series(maps={"uploads": lambda i: i * 3}))
    assert ok["verdict"] == "pass" and any("uploads grew" in w for w in ok["warnings"])


def test_rss_growth_is_a_warning_never_a_failure():
    result = soak.verdict(series(rss_kb=lambda i: 40_000 + i * 2_000))
    assert result["verdict"] == "pass" and any("RSS" in w for w in result["warnings"])
    assert soak.verdict(series(rss_kb=lambda i: 40_000 + (i % 2) * 300))["warnings"] == []


def test_too_few_samples_is_a_failure_not_a_silent_pass():
    assert soak.verdict(make(n=2))["verdict"] == "fail"


# --- the real thing -----------------------------------------------------------
def _shutdown_smoke_runtime(runtime, threads_before, *, budget=2.0):
    """Release child-owned pools, then prove that their threads actually exited."""
    deadline = time.monotonic() + budget
    if not runtime.shutdown(budget=max(0.0, deadline - time.monotonic())):
        raise RuntimeError(f"soak runtime shutdown overdue: {runtime.last_shutdown_overdue}")
    # Runtime.shutdown uses non-blocking executor shutdown after draining work.
    # A finished future is not evidence that its worker has exited yet.
    # Join every new thread, not just named pool workers; unknown survivors fail.
    while True:
        remaining = set(threading.enumerate()) - threads_before
        if not remaining:
            return
        for thread in remaining:
            thread.join(max(0.0, deadline - time.monotonic()))
        remaining = set(threading.enumerate()) - threads_before
        if not remaining:
            return
        if time.monotonic() >= deadline:
            names = sorted(thread.name for thread in remaining)
            raise RuntimeError(f"the soak left threads running: {names}")


def _run_smoke_child(report_path):
    # The whole process is the measurement boundary: unrelated pytest workers'
    # background tasks cannot enter the soak's resource accounting.
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1":
        raise RuntimeError("soak smoke child requires the headless test sandbox")
    import task_runtime

    threads_before = set(threading.enumerate())
    # This child owns the process runtime, unlike an individual room or the
    # pytest parent. Shut it down even if the soak itself raises.
    runtime = task_runtime.shared()
    try:
        result = soak.run(150, report_path=report_path, quiet=True)
        if result["verdict"] != "pass":
            raise RuntimeError(f"soak failed: {result['failures']}")
    finally:
        _shutdown_smoke_runtime(runtime, threads_before)


def _exercise_runtime_teardown(mode):
    import task_runtime

    before = set(threading.enumerate())
    runtime = task_runtime.Runtime(limits={"disk": 1})
    release = threading.Event()
    worker = None
    try:
        if mode == "idle":
            worker = runtime.submit("disk", runtime.scope(), lambda _scope: threading.current_thread()).result(2)
            assert worker.is_alive() and worker not in before
            _shutdown_smoke_runtime(runtime, before)
            assert not worker.is_alive()
        elif mode == "survivor":
            worker = threading.Thread(target=release.wait, name="injected-survivor", daemon=True)
            worker.start()
            with pytest.raises(RuntimeError, match="the soak left threads running.*injected-survivor"):
                _shutdown_smoke_runtime(runtime, before, budget=0.05)
        else:
            raise ValueError(mode)
    finally:
        release.set()
        if worker is not None and mode == "survivor":
            worker.join(2)
        runtime.shutdown()


@pytest.mark.parametrize("mode", ["idle", "survivor"])
def test_smoke_runtime_teardown(mode):
    # Keep the same fresh-process measurement boundary as the real soak.
    completed = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--teardown", mode],
        cwd=ROOT, env=_child_test_env(), capture_output=True, text=True, timeout=10, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


CPU_BUDGET_SECONDS = 40.0


def _children_cpu_seconds():
    """CPU seconds consumed so far by this process's finished children (None where unmeasurable)."""
    try:
        import resource
    except ImportError:  # Windows has no rusage: the wall-clock hang guard still applies
        return None
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def _soak_cpu_budget_overrun(before, after, budget=CPU_BUDGET_SECONDS):
    """The CPU seconds spent when over budget, else None. Unmeasured counts as within budget."""
    if before is None or after is None:
        return None
    spent = after - before
    return spent if spent >= budget else None


def test_cpu_budget_ignores_wall_time_but_catches_real_work():
    assert _soak_cpu_budget_overrun(10.0, 10.0 + 5.0) is None  # a slow wall clock is not a verdict
    assert _soak_cpu_budget_overrun(10.0, 10.0 + 41.0) == pytest.approx(41.0)
    assert _soak_cpu_budget_overrun(None, 3.0) is None


def test_a_150_cycle_soak_passes_quickly_and_writes_a_report(tmp_path):
    report_path = tmp_path / "soak-report.json"
    cpu_before = _children_cpu_seconds()
    # Inherit conftest's private HOME/runtime and child receiver-network fence.
    # No retries or leak tolerances. The budget is the soak's own CPU time: wall time
    # inflates with host load (67 s at load 18, #3627) while the work done does not.
    # The wall-clock timeout is only a hang guard.
    completed = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(report_path)],
        cwd=ROOT, env=_child_test_env(), capture_output=True, text=True, timeout=300, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    spent = _soak_cpu_budget_overrun(cpu_before, _children_cpu_seconds())
    assert spent is None, f"smoke budget is ~20 s of CPU on a normal machine, used {spent:.1f} s"
    saved = json.loads(report_path.read_text(encoding="utf-8"))
    assert saved["verdict"] == "pass" and saved["series"] and saved["simulated_hours"] > 1
    counts = saved["counts"]
    assert counts["seeks"] == 600 and counts["joins"] == 150 and counts["uploads"] >= 30
    assert {"threads", "fds", "rss_kb", "files", "maps"} <= set(saved["series"][0])


def test_cli_returns_nonzero_on_a_failed_verdict(tmp_path, monkeypatch):
    monkeypatch.setattr(soak, "run", lambda cycles, report_path=None, **k: {
        "verdict": "fail", "failures": ["x"], "warnings": [], "series": [], "counts": {}, "cycles": cycles})
    assert soak.main(["--cycles", "5", "--report", str(tmp_path / "r.json")]) == 1
    monkeypatch.setattr(soak, "run", lambda cycles, report_path=None, **k: {"verdict": "pass"})
    assert soak.main(["--cycles", "5", "--report", str(tmp_path / "r.json")]) == 0


# --- deliberate leaks must be caught ---------------------------------------------
def test_a_thread_leak_is_detected():
    def leak(cycle, _ctx):
        event = threading.Event()
        thread = threading.Thread(target=event.wait, name="soak-leak", daemon=True)
        thread.release = event.set                                     # type: ignore[attr-defined]
        thread.start()
    result = soak.run(40, hooks=[leak], quiet=True)
    assert result["verdict"] == "fail" and any("threads grew" in f for f in result["failures"])


def test_a_file_descriptor_leak_is_detected():
    if soak._fds() is None:
        pytest.skip("no /proc/self/fd on this platform")
    held = []
    try:
        result = soak.run(40, hooks=[lambda cycle, _ctx: held.append(open(os.devnull))], quiet=True)
    finally:
        for handle in held:
            handle.close()
    assert result["verdict"] == "fail" and any("fds grew" in f for f in result["failures"])


def test_an_unbounded_map_is_detected():
    def leak(cycle, ctx):
        for i in range(40):                                            # never-expiring lockouts
            ctx.server._lockouts[f"leak-{cycle}-{i}"] = 1e12
    result = soak.run(40, hooks=[leak], quiet=True)
    assert result["verdict"] == "fail" and any("map lockouts reached" in f for f in result["failures"])


if __name__ == "__main__":
    if sys.argv[1] == "--teardown":
        _exercise_runtime_teardown(sys.argv[2])
    else:
        _run_smoke_child(Path(sys.argv[1]))
