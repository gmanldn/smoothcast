"""Every pre-bounce preparation refusal is observable, and a moved baseline is re-prepared (#4081).

Offline and deterministic: no sleeps, no network, no service, no real GUI.
"""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as updater
import managed_activation
import portal_update_runner
import update_admission

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux user service")

TIP, OLD, NEW = "c" * 40, "a" * 40, "b" * 40


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def logged(monkeypatch):
    import error_log
    lines = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: lines.append(message))
    monkeypatch.setattr(update_admission, "prepare_refusal", update_admission.RefusalLog(Clock(), "prepare"))
    return lines


@pytest.fixture
def happy(monkeypatch, tmp_path):
    """Every preparation step succeeds; each test breaks exactly one."""
    import cache_privacy
    monkeypatch.setattr(updater, "setting_enabled", lambda installed: True)
    monkeypatch.setattr(updater, "_stage_state", lambda root: {"commit": TIP})
    monkeypatch.setattr(updater, "selected_revision", lambda installed: OLD)
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda installed, tip: False)
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda installed: None)
    monkeypatch.setattr(updater, "validate_staged", lambda stage, tip, previous: True)
    monkeypatch.setattr(updater, "health_probe", lambda stage, installed=None: True)
    monkeypatch.setattr(updater, "prepare_generation", lambda installed, stage, tip, log=print: True)
    monkeypatch.setattr(managed_activation, "verify_release", lambda installed, tip: None)
    monkeypatch.setattr(cache_privacy, "write_private_json_atomic", lambda path, data: None)
    return lambda tip=TIP: updater.prepare_service_candidate(tmp_path, tmp_path, tip)


def _reasons(lines):
    return [line.split("reason=")[1] for line in lines if "reason=" in line]


def _raise(exc):
    def boom(*args, **kwargs):
        raise exc
    return boom


def test_success_logs_nothing_and_clears_the_last_refusal(happy, logged):
    update_admission.prepare_refusal("stage_invalid")
    assert happy() is True
    assert update_admission.prepare_refusal.reason is None
    assert _reasons(logged) == ["stage_invalid"]


@pytest.mark.parametrize("reason, tip, patch", [
    ("bad_candidate", "nope", {}),
    ("disabled", TIP, {"setting_enabled": lambda installed: False}),
    ("stage_mismatch", TIP, {"_stage_state": lambda root: {"commit": NEW}}),
    ("no_baseline", TIP, {"selected_revision": lambda installed: None}),
    ("already_installed", TIP, {"selected_revision": lambda installed: TIP}),
    ("retry_blocked", TIP, {"automatic_retry_blocked": lambda installed, tip: True}),
    ("stage_invalid", TIP, {"validate_staged": lambda stage, tip, previous: False}),
    ("health_probe", TIP, {"health_probe": lambda stage, installed=None: False}),
    ("generation_failed", TIP, {"prepare_generation": lambda installed, stage, tip, log=print: False}),
    ("prepare_error", TIP, {"health_probe": _raise(OSError("disk"))}),
])
def test_each_prepare_refusal_logs_one_stable_reason_then_throttles(happy, logged, monkeypatch, reason, tip, patch):
    for name, value in patch.items():
        monkeypatch.setattr(updater, name, value)
    assert [happy(tip), happy(tip), happy(tip)] == [False] * 3
    assert _reasons(logged) == [reason]  # once, despite three refusals
    assert update_admission.prepare_refusal.reason == reason
    update_admission.prepare_refusal._clock.now += update_admission.RefusalLog.INTERVAL_S
    happy(tip)
    assert _reasons(logged) == [reason, reason]  # again after the interval


def test_pending_transaction_refusal_is_logged(happy, logged, monkeypatch):
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda installed: {"to": TIP})
    assert happy() is False
    assert _reasons(logged) == ["pending_transaction"]


def test_verify_failure_is_a_logged_prepare_error(happy, logged, monkeypatch):
    monkeypatch.setattr(managed_activation, "verify_release", _raise(RuntimeError("hash")))
    assert happy() is False
    assert _reasons(logged) == ["prepare_error"]


def test_status_reports_the_last_prepare_refusal_beside_bounce_blocked(logged):
    inner = SimpleNamespace(tip=TIP, check=lambda: None, snapshot=lambda: {"state": "available"})

    def prepare(tip):
        return update_admission.prepare_refusal("health_probe")

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False, bounce=lambda tip: True, quit_app=lambda: None,
        clock=Clock(), min_uptime=0, prepare=prepare)
    runner.check()
    snap = runner.snapshot()
    assert (snap["bounce_blocked"], snap["prepare_blocked"]) == ("prepare_refused", "health_probe")


def _latched(baseline):
    calls = []
    inner = SimpleNamespace(tip=TIP, check=lambda: None, snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False, bounce=lambda tip: False, quit_app=lambda: None,
        clock=Clock(), min_uptime=0, prepare=lambda tip: calls.append(tip) or True, baseline=baseline)
    return runner, calls


def test_prepared_candidate_is_reprepared_when_the_baseline_moves():
    base = [OLD]
    runner, calls = _latched(lambda: base[0])
    runner.check()
    runner.check()
    assert calls == [TIP]  # same candidate and baseline: prepared once
    base[0] = NEW  # the installed build changed under the running daemon
    runner.check()
    runner.check()
    assert calls == [TIP, TIP]  # the receipt bound the old baseline, so prepare again, once


def test_unreadable_baseline_does_not_stick_the_latch():
    runner, calls = _latched(_raise(OSError("gone")))
    runner.check()
    runner.check()
    assert calls == []  # an unverifiable baseline cannot authorise preparation or bounce
    assert runner.snapshot()["bounce_blocked"] == "candidate_changed"


def test_restart_proof_uses_loaded_generation_when_selection_is_ahead(monkeypatch, tmp_path):
    import version
    import os
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    monkeypatch.setattr(updater, "selected_revision", lambda _: NEW)
    monkeypatch.setattr(updater, "_silent_primary", lambda *a, **kw: (os.getpid(), "birth", OLD))
    calls = []

    def scope(installed, stage, *, loaded_commit=None):
        calls.append(loaded_commit)
        return {"scope_for": TIP, "scope_against": loaded_commit, "scope": "core",
                "reason": "loaded_path_changed"}

    monkeypatch.setattr(updater, "scope_for_stage", scope)
    assert updater.service_restart_proof(tmp_path, tmp_path / TIP[:12], TIP)
    assert calls == [OLD]
    # An already selected target still requires its actual changed code to run.
    monkeypatch.setattr(updater, "selected_revision", lambda _: TIP)
    assert updater.service_restart_proof(tmp_path, tmp_path / TIP[:12], TIP)
    monkeypatch.setattr(updater, "_silent_primary", lambda *a, **kw: None)
    assert not updater.service_restart_proof(tmp_path, tmp_path / TIP[:12], TIP)


@pytest.mark.parametrize("reason", ["non_loaded_only", "unreadable_running_tree", "invalid_manifest"])
def test_restart_proof_rejects_nonpositive_change_evidence(monkeypatch, tmp_path, reason):
    import version
    import os
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    monkeypatch.setattr(updater, "selected_revision", lambda _: TIP)
    monkeypatch.setattr(updater, "_silent_primary", lambda *a, **kw: (os.getpid(), "birth", OLD))
    monkeypatch.setattr(updater, "scope_for_stage", lambda *a, **kw: {
        "scope_for": TIP, "scope_against": OLD, "scope": "core", "reason": reason})
    assert not updater.service_restart_proof(tmp_path, tmp_path / TIP[:12], TIP)


def test_already_selected_recovery_still_needs_proof_and_preflight(happy, logged, monkeypatch):
    monkeypatch.setattr(updater, "selected_revision", lambda _: TIP)
    monkeypatch.setattr(updater, "_selected_restart_recovery", lambda *a: False)
    assert happy() is False
    assert update_admission.prepare_refusal.reason == "already_installed"
    monkeypatch.setattr(updater, "_selected_restart_recovery", lambda *a: True)
    monkeypatch.setattr(updater, "health_probe", lambda *a, **kw: False)
    assert happy() is False
    assert update_admission.prepare_refusal.reason == "health_probe"
    monkeypatch.setattr(updater, "health_probe", lambda *a, **kw: True)
    monkeypatch.setattr(updater, "prepare_generation", lambda *a, **kw: pytest.fail("already exported"))
    assert happy() is True
    assert update_admission.prepare_refusal.reason is None

def test_real_wiring_reprepares_and_activates_after_the_installed_baseline_moves(happy, monkeypatch, tmp_path):
    """Behavioural latch proof through the public build_runner path (no new argument is used).

    Prepared against baseline A; the installed build becomes B before the bounce window opens;
    the same candidate must be prepared again against B and then activate."""
    import cache_privacy
    import install_location
    import update_installed
    import update_managed
    base, prepared, claimed = [OLD], [], []
    monkeypatch.setattr(updater, "selected_revision", lambda installed: base[0])
    monkeypatch.setattr(updater, "prepare_generation",
                        lambda installed, stage, tip, log=print: prepared.append(base[0]) or True)
    monkeypatch.setattr(cache_privacy, "write_private_json_atomic", lambda path, data: None)

    def claim(installed, stage_root, tip):
        claimed.append(tip)
        return len(claimed) > 1  # the first window is refused; the baseline moves meanwhile

    monkeypatch.setattr(updater, "claim_service_bounce", claim)
    monkeypatch.setattr(updater, "service_stage_root", lambda: tmp_path)
    monkeypatch.setattr(updater, "settle_generation", lambda *a, **k: False)
    monkeypatch.setattr(updater, "service_restart_proof", lambda *a: True)
    monkeypatch.setattr(updater, "update_tip", lambda *a, **k: TIP)
    monkeypatch.setattr(install_location, "boot_service_registered", lambda root: True)
    monkeypatch.setenv("SMOOTHCAST_PNODE_STAGE_OWNER", "1")
    fake = SimpleNamespace(tip=TIP, check=lambda: None, snapshot=lambda: {"state": "available"})
    monkeypatch.setattr(update_installed, "InstalledRunner", lambda *a, **k: fake)
    modules = {"auto_update": updater, "install_location": install_location}
    monkeypatch.setattr(update_managed, "_load_setup_module",
                        lambda root, *names: modules[names[0]] if len(names) == 1 or names[0] == "auto_update" else None)
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    init = portal_update_runner.PersistentStageRunner.__init__
    monkeypatch.setattr(portal_update_runner.PersistentStageRunner, "__init__",
                        lambda self, *a, **k: init(self, *a, **{**k, "min_uptime": 0}))
    quit_calls = []
    runner = portal_update_runner.build_runner({}, root=tmp_path, busy=lambda: False,
                                               quit_app=lambda: quit_calls.append(1), idle_only=True)
    assert isinstance(runner, portal_update_runner.PersistentStageRunner)
    runner.check()
    assert (prepared, claimed, quit_calls) == ([OLD], [TIP], [])  # prepared at A, bounce refused
    base[0] = NEW
    runner.check()
    assert prepared == [OLD, NEW]  # re-prepared against the moved baseline
    assert (claimed, quit_calls) == ([TIP, TIP], [1])  # and then activated


def test_runner_exports_have_one_authoritative_implementation():
    import portal_persistent_update
    import update_runner_wrappers
    assert portal_update_runner.PersistentStageRunner is portal_persistent_update.PersistentStageRunner
    assert portal_update_runner.IdleDaemonRunner is update_runner_wrappers.IdleDaemonRunner
    assert portal_update_runner.RetryableInitRunner is update_runner_wrappers.RetryableInitRunner


def test_no_restart_scope_never_promises_or_arms_restart():
    inner = SimpleNamespace(tip=TIP, check=lambda: None,
                            snapshot=lambda: {"state": "available", "restart_scope": "none"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: True, settle=lambda _: False,
        bounce=lambda _: pytest.fail("must not bounce"), quit_app=lambda: pytest.fail("must not quit"))
    runner.check()
    snap = runner.snapshot()
    assert snap["needs_restart"] is False and snap["bounce_blocked"] == "settlement_pending"
    assert "without restarting" in snap["message"]
    result = runner.apply()
    assert result["armed"] is False and result["restarted"] is False
    assert "without restarting" in result["message"]


@pytest.mark.parametrize("reason,expected", [
    ("unreadable_running_tree", "unreadable_running_tree"),
    ("unreadable_stage", "unreadable_stage"),
    ("oversized", "oversized"),
    ("invalid_manifest", "invalid_manifest"),
    ("non_loaded_only", None),
    ("identical", None),
    ("loaded_path_changed", None),
    ("/private/path", "unknown_scope"),
])
def test_restart_proof_reports_bounded_diagnostics_without_changing_authority(
        monkeypatch, tmp_path, reason, expected):
    import error_log
    import version
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    monkeypatch.setattr(updater, "selected_revision", lambda _: OLD)
    monkeypatch.setattr(updater, "scope_for_stage", lambda *a, **kw: {
        "scope_for": TIP, "scope_against": OLD,
        "scope": "none" if reason in ("identical", "non_loaded_only") else "core",
        "reason": reason})
    logged = []
    monkeypatch.setattr(error_log, "log_throttled",
                        lambda key, message, **kw: logged.append((key, message, kw)))
    assert updater.service_restart_proof(tmp_path, tmp_path / TIP[:12], TIP) is (
        reason == "loaded_path_changed")
    if expected is None:
        assert logged == []
    else:
        assert len(logged) == 1
        assert logged[0][2]["code"] == "app.update_scope_failed"
        assert logged[0][1].endswith("reason=" + expected)
        assert "/private/path" not in repr(logged)


def test_restart_proof_diagnostic_failure_cannot_authorise_restart(monkeypatch, tmp_path):
    import error_log
    import version
    monkeypatch.setattr(version, "RUNNING_REVISION", OLD)
    monkeypatch.setattr(updater, "selected_revision", lambda _: OLD)
    monkeypatch.setattr(updater, "scope_for_stage", lambda *a, **kw: {
        "scope_for": TIP, "scope_against": OLD, "scope": "core", "reason": "unreadable_stage"})
    monkeypatch.setattr(error_log, "log_throttled", _raise(OSError("log unavailable")))
    assert not updater.service_restart_proof(tmp_path, tmp_path / TIP[:12], TIP)
