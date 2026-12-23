"""Update diagnostic failure is evidence, never restart authority."""

import error_log
import update_admission
from portal_persistent_update import PersistentStageRunner


def test_update_diagnostic_reports_failure_and_recovery_without_private_text(monkeypatch):
    calls = []

    def broken(*args, **kwargs):
        raise OSError("logger unavailable")

    exc = RuntimeError("private path and token")
    monkeypatch.setattr(error_log, "log_throttled", broken)
    assert update_admission.log_failure("update_settle", exc) is False
    monkeypatch.setattr(error_log, "log_throttled", lambda *a, **kw: calls.append((a, kw)))
    assert update_admission.log_failure("update_settle", exc) is True
    assert calls == [(('update_settle', 'Update step failed (RuntimeError)'),
                      {"code": "app.update_prepare_failed"})]


def test_failed_settlement_diagnostic_is_visible_without_restart_authority(monkeypatch):
    class Candidate:
        tip = "a" * 40

        def snapshot(self):
            return {"state": "available", "restart_scope": "full"}

        def check(self):
            return self.snapshot()

    def failed_settlement(tip):
        raise RuntimeError("private path and token")

    def broken_log(*args, **kwargs):
        raise OSError("logger unavailable")

    effects = []
    runner = PersistentStageRunner(Candidate(), lambda: True,
                                   settle=failed_settlement, busy=lambda: False,
                                   bounce=lambda tip: effects.append(tip) or True,
                                   quit_app=lambda: effects.append("quit"), min_uptime=0)
    assert runner.snapshot().get("step_diagnostic_failed") is False
    monkeypatch.setattr(error_log, "log_throttled", broken_log)
    status = runner.check()
    assert status.get("step_diagnostic_failed") is True
    assert status.get("bounce_blocked") == "restart_unproven"
    assert status["state"] == "deferred"
    assert effects == []
    monkeypatch.setattr(error_log, "log_throttled", lambda *a, **kw: None)
    status = runner.check()
    assert status.get("step_diagnostic_failed") is False
    assert status.get("bounce_blocked") == "restart_unproven"
    assert effects == []
