"""GTK-free device discovery core: scan, scheduling, merge, add-by-IP. Fakes only, no network."""
from __future__ import annotations

import subprocess
import sys
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from async_jobs import UserFacingError
import device_discovery_core as core


class Runtime:
    def __init__(self):
        self.cancelled = False

    def scope(self, **_kw):
        runtime = self
        return SimpleNamespace(cancel=lambda: setattr(runtime, "cancelled", True))

    def submit(self, _domain, scope, fn):
        future = Future()
        try:
            future.set_result(fn(scope))
        except BaseException as exc:  # noqa: BLE001
            future.set_exception(exc)
        return future


def boom():
    raise RuntimeError("no mdns")


def test_scan_receivers_returns_both_and_cancels_scope():
    rt = Runtime()
    assert core.scan_receivers(lambda: ["tv"], lambda: ["r"], rt) == (["tv"], ["r"])
    assert rt.cancelled


def test_one_protocol_failure_keeps_the_other():
    assert core.scan_receivers(boom, lambda: ["r"], Runtime()) == (None, ["r"])
    assert core.scan_receivers(lambda: ["tv"], boom, Runtime()) == (["tv"], None)


def test_both_failing_raises_user_facing_error_with_detail():
    with pytest.raises(UserFacingError) as info:
        core.scan_receivers(boom, boom, Runtime())
    assert "Cast discovery: no mdns" in str(info.value)
    assert "DLNA discovery: no mdns" in str(info.value)


def test_merge_keeps_stale_rows_for_failed_protocol():
    old_cast, old_dlna = ["old"], [SimpleNamespace(key="DLNA · Old")]
    merged = core.merge_scan_result((None, None), old_cast, old_dlna)
    assert merged.cast_devices is old_cast and merged.dlna_devices is old_dlna
    assert (merged.cast_fresh, merged.dlna_fresh) == (False, False)
    assert list(merged.dlna_by_key) == ["DLNA · Old"]
    new = [SimpleNamespace(key="DLNA · New")]
    merged = core.merge_scan_result((["tv"], new), old_cast, old_dlna)
    assert merged.cast_devices == ["tv"] and list(merged.dlna_by_key) == ["DLNA · New"]
    assert merged.cast_fresh and merged.dlna_fresh


def test_merge_plain_list_is_cast_only_and_fresh():
    merged = core.merge_scan_result(["tv"], [], [])
    assert merged.cast_devices == ["tv"] and merged.dlna_devices == []
    assert merged.cast_fresh and merged.dlna_fresh


def scheduler(closing=False):
    state = SimpleNamespace(scan_busy=False, _scan_again=False, _closing=closing)
    log, jobs = [], []
    sched = core.ScanScheduler(
        state, lambda work, done, failed, domain: jobs.append((work, done, failed, domain)),
        lambda: "work", lambda: log.append("start"), lambda d: log.append(("publish", d)),
        lambda m: log.append(("fail", m)), lambda: log.append("rescan"))
    return state, sched, jobs, log


def test_scan_runs_once_and_queues_a_single_refresh():
    state, sched, jobs, log = scheduler()
    sched.scan()
    sched.scan()
    sched.scan()
    assert len(jobs) == 1 and state.scan_busy and state._scan_again and jobs[0][3] == "discovery"
    assert log == ["start"]


def test_queued_refresh_publishes_before_rescanning():
    state, sched, jobs, log = scheduler()
    sched.scan()
    sched.scan()
    jobs[0][1]("snapshot")
    assert log == ["start", ("publish", "snapshot"), "rescan"] and not state.scan_busy


def test_plain_completion_and_failure_publish_or_report():
    state, sched, jobs, log = scheduler()
    sched.scan()
    jobs[0][1]("snap")
    state.scan_busy = True
    jobs[0][2]("bad")
    assert log == ["start", ("publish", "snap"), ("fail", "bad")]


def test_failure_with_queued_refresh_rescans_silently():
    state, sched, jobs, log = scheduler()
    sched.scan()
    sched.scan()
    jobs[0][2]("bad")
    assert log == ["start", "rescan"] and not state.scan_busy


def test_closing_drops_late_results():
    state, sched, jobs, log = scheduler()
    sched.scan()
    state._closing = True
    jobs[0][1]("late")
    assert log == ["start"] and not state.scan_busy
    state.scan_busy = True
    jobs[0][2]("late")
    assert log == ["start"] and not state.scan_busy


def test_add_manual_target_selects_and_clears_uuid():
    cfg, saved = {"device": "TV", "device_uuid": "u", "cast_targets": ["10.0.0.9"]}, []
    assert core.add_manual_target(cfg, " 10.0.0.5 ", str.strip, saved.append) == "10.0.0.5"
    assert cfg == {"device": "10.0.0.5", "device_uuid": "", "cast_targets": ["10.0.0.9", "10.0.0.5"]}
    assert saved == [cfg]


def test_add_manual_target_caps_list_and_rejects_invalid_untouched():
    cfg = {"device": "TV", "cast_targets": [f"10.0.0.{i}" for i in range(32)]}
    core.add_manual_target(cfg, "10.0.1.1", str, lambda c: None)
    assert len(cfg["cast_targets"]) == 32 and cfg["cast_targets"][-1] == "10.0.1.1"
    cfg2, saved = {"device": "TV"}, []

    def bad(_text):
        raise ValueError("no")
    with pytest.raises(ValueError):
        core.add_manual_target(cfg2, "x", bad, saved.append)
    assert cfg2 == {"device": "TV"} and not saved


def test_core_imports_without_gi():
    code = ("import sys; sys.modules['gi']=None; sys.path.insert(0, %r);"
            "import device_discovery_core" % str(SRC))
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_discovery_has_reserved_capacity_under_general_network_saturation():
    import threading
    import task_runtime

    runtime = task_runtime.Runtime()
    release = threading.Event()
    started = [threading.Event() for _ in range(task_runtime.LIMITS["network"])]

    def block(scope, ready):
        ready.set()
        release.wait(5)

    try:
        for ready in started:
            runtime.submit("network", runtime.scope(), lambda s, ready=ready: block(s, ready))
        assert all(ready.wait(2) for ready in started)

        def dlna():
            detail = runtime.submit("discovery_detail", runtime.scope(), lambda _: "renderer")
            return [detail.result(timeout=1)]

        scan = runtime.submit("network_probe", runtime.scope(),
                              lambda _: core.scan_receivers(lambda: ["cast"], dlna, runtime))
        assert scan.result(timeout=2) == (["cast"], ["renderer"])
    finally:
        release.set()
        runtime.shutdown()
