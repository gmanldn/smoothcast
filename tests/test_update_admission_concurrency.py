"""Granite 1: restart admission observed across real threads, without a live node."""
from concurrent.futures import ThreadPoolExecutor
import gc
import threading
import weakref

import pytest

from update_admission import Admission


@pytest.mark.parametrize("busy", [False, True])
def test_pending_probe_fences_work_and_competing_reservations(busy):
    gate = Admission()
    entered, finish = threading.Event(), threading.Event()
    effects, second_checks = [], []

    @gate.wrap(lambda: "fenced")
    def work():
        effects.append("work")
        return "ran"

    def probe():
        entered.set()
        assert finish.wait(5), "fixture failed to release probe"
        return busy

    def contender():
        return work(), gate.reserve(lambda: second_checks.append("probe") or False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        reservation = pool.submit(gate.reserve, probe)
        try:
            assert entered.wait(5)
            # A blocked activity query must not hold the admission mutex.
            assert pool.submit(contender).result(timeout=2) == ("fenced", False)
            assert effects == [] and second_checks == []
        finally:
            finish.set()
        assert reservation.result(timeout=5) is (not busy)
    try:
        assert work() == ("ran" if busy else "fenced")
        assert effects == (["work"] if busy else [])
        if not busy:
            assert not gate.reserve(lambda: False)
    finally:
        gate.release()
    assert work() == "ran"


class _ArrivalAfterRelease:
    """Deterministic interleaving: admit a new transfer after each mutex release."""

    def __init__(self, mutex, arrive, results):
        self.mutex, self.arrive, self.results, self.arriving = mutex, arrive, results, False

    def __enter__(self):
        self.mutex.acquire()

    def __exit__(self, *exc):
        self.mutex.release()
        if not self.arriving:
            self.arriving = True
            try:
                self.results.append(self.arrive())
            finally:
                self.arriving = False


def test_one_completed_transfer_does_not_hide_another_active_transfer():
    gate = Admission()
    entered = [threading.Event(), threading.Event()]
    finish = [threading.Event(), threading.Event()]

    @gate.wrap(lambda: "fenced")
    def transfer(index):
        entered[index].set()
        assert finish[index].wait(5), "fixture failed to release transfer"
        return index

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(transfer, i) for i in range(2))
        try:
            assert all(event.wait(5) for event in entered)
            assert not gate.reserve(lambda: False)
            finish[0].set()
            assert first.result(timeout=5) == 0
            # Refusal must not fence, even briefly: a transfer arriving whenever
            # the admission mutex is free is still admitted.
            mutex, arrivals = gate._lock, []
            gate._lock = _ArrivalAfterRelease(mutex, gate.wrap(lambda: "fenced")(lambda: "ran"), arrivals)
            try:
                assert not gate.reserve(lambda: False)
            finally:
                gate._lock = mutex
            assert arrivals and set(arrivals) == {"ran"}
        finally:
            for event in finish:
                event.set()
        assert second.result(timeout=5) == 1
    assert gate.reserve(lambda: False)
    gate.release()


def test_raising_transfer_releases_active_admission():
    gate = Admission()

    @gate.wrap(lambda: "fenced")
    def broken():
        raise OSError("synthetic transfer failure")

    with pytest.raises(OSError, match="synthetic transfer failure"):
        broken()
    assert gate.reserve(lambda: False)
    assert broken() == "fenced"
    gate.release()


def test_all_live_probes_must_agree_and_retired_probe_is_not_retained():
    gate = Admission()

    class Peer:
        def __init__(self, busy):
            self.busy = busy

        def activity(self):
            return self.busy

    first, second = Peer(False), Peer(True)
    gate.register_probe(first.activity)
    gate.register_probe(second.activity)
    assert not gate.reserve(lambda: False)
    first.busy, second.busy = True, False
    assert not gate.reserve(lambda: False)
    retired = weakref.ref(first)
    del first
    gc.collect()
    assert retired() is None
    assert gate.reserve(lambda: False)
    gate.release()
