"""Idle update reservation is exclusive with transfer admission."""
import threading

import update_admission


def test_active_admission_defers_restart_and_reservation_fences_new_work():
    gate = update_admission.Admission()
    entered, release = threading.Event(), threading.Event()

    @gate.wrap(lambda: "busy")
    def work():
        entered.set()
        release.wait(2)
        return "ok"

    thread = threading.Thread(target=work)
    thread.start()
    try:
        assert entered.wait(1)
        assert not gate.reserve(lambda: False)
    finally:
        release.set()
        thread.join(2)
    assert gate.reserve(lambda: False)
    assert work() == "busy"
    assert not gate.reserve(lambda: False)
    gate.release()
    assert work() == "ok"


def test_probe_and_unknown_activity_defer_without_stranding_admission():
    gate = update_admission.Admission()

    class Remote:
        busy = True

        def update_busy(self):
            return self.busy

    remote = Remote()
    gate.register_probe(remote.update_busy)
    work = gate.wrap(lambda: False)(lambda: True)
    assert not gate.reserve(lambda: False)
    assert work()
    remote.busy = False

    def unknown():
        raise RuntimeError("unknown")

    assert not gate.reserve(unknown)
    assert work()
    assert gate.reserve(lambda: False)
    assert not work()
    gate.release()


def test_unreadable_activity_refuses_the_restart_and_is_logged(monkeypatch):
    import error_log
    logged = []
    monkeypatch.setattr(error_log, "log", lambda *a, **k: logged.append(k.get("code")))
    gate = update_admission.Admission()

    def broken():
        raise RuntimeError("probe failed")

    assert not gate.reserve(broken)
    assert logged == ["runtime.background_job_failed"]
    assert gate.reserve(lambda: False)  # the failed reservation was released


def test_only_explicit_false_allows_idle_reservation():
    gate = update_admission.Admission()
    work = gate.wrap(lambda: "fenced")(lambda: "admitted")

    class Remote:
        busy = False

        def update_busy(self):
            return self.busy

    remote = Remote()
    gate.register_probe(remote.update_busy)
    for ambiguous in (None, 0, "", [], {}, True, "unknown"):
        assert not gate.reserve(lambda: ambiguous)
        assert work() == "admitted"
        remote.busy = ambiguous
        assert not gate.reserve(lambda: False)
        assert work() == "admitted"
        remote.busy = False
    assert gate.reserve(lambda: False)
    assert work() == "fenced"
    gate.release()
    assert work() == "admitted"


def test_probe_and_logging_failure_cannot_strand_admission(monkeypatch):
    import error_log

    def failed(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(error_log, "log", failed)
    gate = update_admission.Admission()

    class Remote:
        def update_busy(self):
            return failed()

    remote = Remote()
    gate.register_probe(remote.update_busy)
    assert not gate.reserve(lambda: False)
    assert gate.wrap(lambda: False)(lambda: True)()
    # Weak probe registration must not retain a retired service.
    del remote
    assert not gate.reserve(failed)
    assert gate.reserve(lambda: False)
    gate.release()



def test_diagnostic_failure_is_retained_until_successful_write(monkeypatch):
    import error_log

    gate = update_admission.Admission()

    def broken():
        raise RuntimeError("probe failed")

    def bad_log(*args, **kwargs):
        raise ValueError("logger failed")

    monkeypatch.setattr(error_log, "log", bad_log)
    assert not gate.reserve(broken)
    assert gate.diagnostic_failed is True
    assert gate.reserve(lambda: False)
    gate.release()
    monkeypatch.setattr(error_log, "log", lambda *a, **kw: None)
    assert not gate.reserve(broken)
    assert gate.diagnostic_failed is False
    assert gate.reserve(lambda: False)
    gate.release()


def test_refusal_logger_failure_keeps_reason_and_throttle(monkeypatch):
    import error_log

    now = [0.0]
    calls = []
    refusal = update_admission.RefusalLog(clock=lambda: now[0])

    def bad_log(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("logger failed")

    monkeypatch.setattr(error_log, "log", bad_log)
    assert refusal("admission_busy") is False
    assert refusal.reason == "admission_busy"
    assert refusal.diagnostic_failed is True
    now[0] = 59
    assert refusal("admission_busy") is False
    assert len(calls) == 1
    monkeypatch.setattr(error_log, "log", lambda *a, **kw: calls.append(a))
    now[0] = 60
    assert refusal("admission_busy") is False
    assert len(calls) == 2
    assert refusal.diagnostic_failed is False
