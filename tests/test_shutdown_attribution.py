"""A slow exit names the stage that was slow, locally and in developer telemetry (#9280)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import error_log
import portal_host_core
import shutdown_plan

spec = importlib.util.spec_from_file_location(
    "publish_telemetry_attribution", Path(__file__).resolve().parents[1] / "scripts/publish_telemetry.py")
telemetry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(telemetry)

CODE = "runtime.shutdown_slow"


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def spend(self, seconds: float):
        def work():
            self.now += seconds
            return seconds
        return work


def _plan():
    clock, said = Clock(), []
    return shutdown_plan.ShutdownPlan(clock=clock, log=said.append), clock, said


# ---------------------------------------------------------------- measure
def test_measure_times_a_stage_returns_its_result_and_names_an_overrun():
    plan, clock, said = _plan()
    assert plan.measure("mpris", clock.spend(0.1)) == 0.1
    assert plan.measure("portals", clock.spend(1.9), deadline=1.5) == 1.9
    steps = {step["name"]: step for step in plan.report()["steps"]}
    assert steps["mpris"] == {"name": "mpris", "ms": 100.0, "overran": False, "abandoned": False, "error": None}
    assert steps["portals"]["overran"] and steps["portals"]["ms"] == 1900.0
    assert said == ["Shutdown step 'portals' took 1900 ms (limit 1500 ms)"]
    assert plan.report()["overruns"] == ["portals"] and plan.report()["longest"] == "portals"


def test_measure_lets_the_stage_fail_as_before_but_records_it():
    plan, _clock, said = _plan()
    with pytest.raises(OSError, match="socket gone"):
        plan.measure("core", mock.Mock(side_effect=OSError("socket gone")))
    assert plan.report()["steps"][0]["error"] == "OSError"
    assert said == ["Shutdown step 'core' failed: OSError"]  # the type only, never the message


def test_measure_runs_a_repeated_name_without_recording_it_twice():
    plan, clock, _said = _plan()
    plan.measure("core", clock.spend(0.1))
    assert plan.measure("core", clock.spend(0.2)) == 0.2
    assert [step["name"] for step in plan.report()["steps"]] == ["core"]


def test_an_exit_over_budget_with_no_slow_step_names_the_longest_one():
    # Reproducer: the daemon closed its portals after the plan, untimed, and the
    # log said only "slow steps: none".
    plan, clock, _said = _plan()
    plan.run("settings", clock.spend(0.2))
    plan.measure("portals", clock.spend(1.2), deadline=1.5)
    host = mock.Mock()
    host.__dict__["_shutdown_plan_obj"] = plan
    with mock.patch.object(error_log, "log") as log, \
            mock.patch.object(shutdown_plan.ShutdownLedger, "end"), \
            mock.patch.object(portal_host_core.latency_stats, "record_shutdown"):
        portal_host_core.finish_shutdown(host)
    (message,), kwargs = log.call_args
    assert kwargs == {"code": CODE}
    assert message == "Shutdown took 1400 ms (budget 1000 ms); slow steps: none; longest: portals"


# ---------------------------------------------------------------- the closed set
def test_every_step_of_the_window_exit_is_in_the_closed_set():
    import test_lifecycle_core as harness
    host = harness.make_host(session=False)
    assert harness.run(host, harness.core.allow_confirm) is False
    names = {step["name"] for step in host.plan.report()["steps"]}
    assert len(names) >= 10 and names <= shutdown_plan.STEPS


def test_every_stage_of_the_daemon_exit_is_timed_and_in_the_closed_set(monkeypatch):
    import sc_core_steps
    import test_headless_lifecycle as harness
    owner, _receiver = harness._playing()
    plans = []
    real = sc_core_steps.headless_lifecycle.shutdown

    def shutdown(*args, **kwargs):
        plans.append(real(*args, **kwargs))
        return plans[-1]

    closed = []
    monkeypatch.setattr(sc_core_steps.headless_lifecycle, "shutdown", shutdown)
    monkeypatch.setattr(sc_core_steps.daemon_launch, "clear_endpoint", lambda: None)
    monkeypatch.setattr(sc_core_steps.mpris_service, "stop", lambda: closed.append("mpris"))
    portal = mock.Mock(close=lambda: closed.append("portal"))
    core = mock.Mock(stop=lambda: closed.append("core"))
    server = mock.Mock(close=lambda: closed.append("server"))
    sc_core_steps.shutdown(owner, [portal, portal], server, core, mock.Mock())
    # Order and effects are unchanged: the plan stops the core once, the teardown again.
    assert closed == ["core", "mpris", "portal", "portal", "core", "server"]
    names = [step["name"] for step in plans[0]._plan.report()["steps"]]
    assert set(names) <= shutdown_plan.STEPS and len(names) == len(set(names))
    assert {"receiver_stop", "mpris", "portals", "receiver_detach", "core"} <= set(names)


def test_the_daemon_records_slow_steps_under_the_telemetry_code():
    import headless_lifecycle
    with mock.patch.object(error_log, "log") as log:
        host = headless_lifecycle.ShutdownHost(mock.Mock(has_receiver=False), save_state=bool, stop_core=bool)
        host._plan._clock = clock = Clock()
        host._plan.measure("portals", clock.spend(2.0), deadline=1.5)
    log.assert_called_once_with("Shutdown step 'portals' took 2000 ms (limit 1500 ms)", code=CODE)


# ---------------------------------------------------------------- telemetry export
def _record(message: str, code: str = CODE, stamp: str = "2026-12-24T10:00:00") -> str:
    return f"{stamp} [code:{code}] {message}"


def _real_shutdown_messages() -> list[str]:
    """Lines the product itself writes, so the export stays in step with their wording."""
    plan, clock, said = _plan()
    plan.measure("portals", clock.spend(1.9), deadline=1.5)
    plan.run("settings", mock.Mock(side_effect=ValueError("/home/alice/secret.json")))
    plan.run("brand_new_step", clock.spend(0.5))
    host = mock.Mock()
    host.__dict__["_shutdown_plan_obj"] = plan
    with mock.patch.object(error_log, "log", side_effect=lambda message, **_kw: said.append(message)), \
            mock.patch.object(shutdown_plan.ShutdownLedger, "end"), \
            mock.patch.object(portal_host_core.latency_stats, "record_shutdown"):
        portal_host_core.finish_shutdown(host)
    return said


def test_export_counts_slow_steps_and_job_sites_by_closed_labels_only():
    records = [_record(message) for message in _real_shutdown_messages()]
    records += [
        _record("Shutdown took 1400 ms (budget 1000 ms); slow steps: none; longest: portals"),
        _record("Shutdown took 1400 ms (budget 1000 ms); slow steps: none"),  # older builds
        _record("something else entirely about /home/alice"),
        _record(error_log.site_tag("ui_async") + "job failed: /home/alice/film.mkv", error_log.BACKGROUND_CODE),
        _record(error_log.site_tag("ui_async") + "again", error_log.BACKGROUND_CODE),
        _record(error_log.site_tag("not_a_site") + "x", error_log.BACKGROUND_CODE),
        _record("no label", error_log.BACKGROUND_CODE),
        _record("Shutdown step 'portals' took 9 ms", "media.catalogue_write"),  # another code: ignored
    ]
    detail = telemetry._error_detail(records)
    assert detail == {
        CODE: {"longest_portals": 1, "other": 2, "over_budget": 1, "over_budget_only": 1,
               "portals": 1, "settings": 1},
        error_log.BACKGROUND_CODE: {"other": 1, "ui_async": 2, "unlabelled": 1},
    }
    assert telemetry._valid_error_detail(detail)
    assert "alice" not in repr(detail) and "1400" not in repr(detail)
    assert telemetry._error_detail([]) == {} and telemetry._error_detail(["plain line"]) == {}


def test_snapshot_carries_detail_only_for_the_window_and_only_when_present(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry.time, "time", lambda: 1_800_000_000)
    monkeypatch.setattr(telemetry.install_store, "activity_summary", lambda **_kw: {"by_type": {}})
    monkeypatch.setattr(telemetry.version, "RUNNING_REVISION", "d" * 40)
    monkeypatch.setattr(telemetry, "_activity_start", lambda _db, _now: 1_799_999_000)
    from datetime import datetime
    inside = datetime.fromtimestamp(1_799_999_500).isoformat(timespec="seconds")
    before = datetime.fromtimestamp(1_799_990_000).isoformat(timespec="seconds")
    records = [_record("Shutdown step 'portals' took 1900 ms (limit 1500 ms)", stamp=inside),
               _record("Shutdown step 'core' took 900 ms (limit 400 ms)", stamp=before)]
    monkeypatch.setattr(telemetry.error_tail, "read_records", lambda _log: records)
    result = telemetry.snapshot(db=tmp_path / "install-state.sqlite3")
    assert result["errors"] == {CODE: 1}
    assert result["error_detail"] == {CODE: {"portals": 1}}
    assert telemetry.valid_snapshot(result)
    monkeypatch.setattr(telemetry.error_tail, "read_records", lambda _log: [])
    assert "error_detail" not in telemetry.snapshot(db=tmp_path / "install-state.sqlite3")


@pytest.mark.parametrize("line,key", [
    ("Shutdown took 1400 ms (budget 1000 ms); slow steps: none; longest: receiver_stop", "longest_receiver_stop"),
    ("Shutdown took 1400 ms (budget 1000 ms); slow steps: none; longest: portals", "longest_portals"),
    ("Shutdown took 1400 ms (budget 1000 ms); slow steps: none; longest: none", "over_budget_only"),
    ("Shutdown took 1400 ms (budget 1000 ms); slow steps: none; longest: alice_laptop", "over_budget_only"),
    ("Shutdown took 1400 ms (budget 1000 ms); slow steps: none", "over_budget_only"),
    ("Shutdown took 2400 ms (budget 1000 ms); slow steps: portals; longest: portals", "over_budget"),
])
def test_an_over_budget_exit_is_exported_by_its_longest_closed_set_step(line, key):
    # Evidence from an enrolled host: every slow exit was "no step overran", one opaque label.
    detail = telemetry._error_detail([_record(line)])
    assert detail == {CODE: {key: 1}}
    assert telemetry.valid_snapshot(_entry(error_detail=detail))
    assert not telemetry.valid_snapshot(_entry(error_detail={CODE: {"longest_alice_laptop": 1}}))


def test_the_real_over_budget_line_is_the_one_the_export_reads():
    plan, clock, _said = _plan()
    plan.measure("receiver_stop", clock.spend(1.3), deadline=5.0)
    host = mock.Mock()
    host.__dict__["_shutdown_plan_obj"] = plan
    with mock.patch.object(error_log, "log") as log, \
            mock.patch.object(shutdown_plan.ShutdownLedger, "end"), \
            mock.patch.object(portal_host_core.latency_stats, "record_shutdown"):
        portal_host_core.finish_shutdown(host)
    assert telemetry._error_detail([_record(log.call_args[0][0])]) == {CODE: {"longest_receiver_stop": 1}}


def _entry(**extra):
    return {"observed_at": 5, "build_sha": "a" * 40, "activity": {}, "errors": {}, **extra}


def test_ring_accepts_valid_detail_and_snapshots_without_it():
    good = _entry(error_detail={CODE: {"portals": 2, "over_budget_only": 1},
                                error_log.BACKGROUND_CODE: {"ui_async": 1}})
    assert telemetry.valid_snapshot(_entry()) and telemetry.valid_snapshot(good)
    ring = telemetry.advance({"schema": 1, "snapshots": [_entry()]}, dict(good, observed_at=6))
    assert ring["snapshots"][-1]["error_detail"] == good["error_detail"]


@pytest.mark.parametrize("detail", [
    {}, [], "portals", {CODE: {}}, {CODE: {"portals": 0}}, {CODE: {"portals": -1}},
    {CODE: {"portals": 1.0}}, {CODE: {"portals": True}}, {CODE: {"portals": 262145}},
    {CODE: {"/home/alice": 1}}, {CODE: {"ui_async": 1}}, {CODE: ["portals"]},
    {"media.catalogue_write": {"portals": 1}}, {error_log.BACKGROUND_CODE: {"portals": 1}},
])
def test_ring_rejects_malformed_or_unlisted_detail(detail):
    assert not telemetry.valid_snapshot(_entry(error_detail=detail))
