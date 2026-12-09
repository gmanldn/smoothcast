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
