"""Re-prove all registered activity after the restart claim, before voluntary exit."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading

import pytest

from portal_persistent_update import PersistentStageRunner
import update_admission

TIP = "a" * 40


class Peer:
    busy = False

    def activity(self):
        return self.busy


@pytest.fixture
def bounce(monkeypatch):
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    calls = []
    runner = SimpleNamespace(
        _bounce=lambda tip: True, _busy=lambda: False,
        _casting=lambda: False, _quit=lambda: calls.append("quit"),
        _ready_tip=lambda tip: True, _baseline=None,
        _prepare_ahead=lambda tip: True, _preparation_current=lambda *a: True,
        _clock=lambda: 1000, _started=0, _min_uptime=0,
        _page_holds=lambda: False, _restarting=False,
        _refuse=update_admission.RefusalLog(clock=lambda: 1000),
        _release_bounce=lambda tip: calls.append("release"),
    )
    work = gate.wrap(lambda: "fenced")(lambda: "admitted")

    def run():
        PersistentStageRunner._try_bounce(runner, TIP, (TIP, None), False)

    yield gate, runner, calls, work, run
    gate.release()


@pytest.mark.parametrize("busy", [True, None, 0])
def test_claim_does_not_hide_changed_registered_activity(bounce, busy):
    gate, runner, calls, work, run = bounce
    peer = Peer()
    gate.register_probe(peer.activity)

    def claim(tip):
        peer.busy = busy
        assert work() == "fenced"
        return True

    runner._bounce = claim
    run()
    assert not runner._restarting and runner._refuse.reason == "admission_changed"
    assert calls == ["release"] and work() == "admitted"


def test_new_busy_probe_registered_during_claim_is_checked(bounce):
    gate, runner, calls, work, run = bounce
    peer = Peer()
    peer.busy = True

    def claim(tip):
        gate.register_probe(peer.activity)
        return True

    runner._bounce = claim
    run()
    assert not runner._restarting and runner._refuse.reason == "admission_changed"
    assert calls == ["release"] and work() == "admitted"


def test_registration_during_final_probe_invalidates_idle_set(bounce):
    gate, runner, calls, work, run = bounce
    late = Peer()
    late.busy = True

    class RegisteringPeer:
        checks = 0

        def activity(self):
            self.checks += 1
            if self.checks == 2:
                gate.register_probe(late.activity)
            return False

    peer = RegisteringPeer()
    gate.register_probe(peer.activity)
    run()
    assert not runner._restarting and runner._refuse.reason == "admission_changed"
    assert calls == ["release"] and work() == "admitted"


@pytest.mark.parametrize("answer", [False, None, 1, "false", {"ok": False}, [False]])
def test_restart_claim_must_be_explicit_true(bounce, answer):
    gate, runner, calls, work, run = bounce
    runner._bounce = lambda tip: answer
    run()
    assert not runner._restarting and runner._refuse.reason == "claim_refused"
    assert calls == [] and work() == "admitted"


def test_success_still_keeps_admission_reserved_until_exit(bounce):
    gate, runner, calls, work, run = bounce
    peer = Peer()
    gate.register_probe(peer.activity)
    run()
    assert runner._restarting and runner._refuse.reason is None
    assert calls == ["quit"] and work() == "fenced"


def test_probe_registered_during_initial_reservation_defers_without_deadlock():
    gate = update_admission.Admission()
    entered, finish = threading.Event(), threading.Event()
    peer = Peer()
    peer.busy = True

    def busy():
        entered.set()
        assert finish.wait(5)
        return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        reserve = pool.submit(gate.reserve, busy)
        try:
            assert entered.wait(5)
            pool.submit(gate.register_probe, peer.activity).result(timeout=2)
        finally:
            finish.set()
        assert reserve.result(timeout=5) is False
    assert gate.wrap(lambda: False)(lambda: True)()
    assert not gate.reserve(lambda: False)
    peer.busy = False
    assert gate.reserve(lambda: False)
    gate.release()
