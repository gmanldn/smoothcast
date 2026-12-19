"""Probe terminal accounting using synthetic futures, no network or sleeps."""
from concurrent.futures import Future
import random
from types import SimpleNamespace

import mesh_service as svc
import mesh_visibility as mv


class Queue:
    def __init__(self):
        self.refuse = True
        self.callbacks = []

    def call_soon_threadsafe(self, callback):
        if self.refuse:
            return False
        self.callbacks.append(callback)
        return True


class Runtime:
    def __init__(self):
        self.jobs = []
        self.refuse = False

    def scope(self, **_kwargs):
        return SimpleNamespace(cancelled=False)

    def submit(self, lane, scope, work):
        assert lane == "network"
        if self.refuse:
            return None
        future = Future()
        self.jobs.append((future, scope, work))
        return future

    def finish(self, index, *, expired=False):
        future, scope, work = self.jobs[index]
        scope.cancelled = expired
        assert future.set_running_or_notify_cancel()
        future.set_result(work(scope))


def rig(monkeypatch, count=3):
    service = object.__new__(svc.MeshService)
    service._loop = Queue()
    service._probe_runtime = Runtime()
    service.state = "running"
    clock = SimpleNamespace(monotonic=lambda: 0.0,
                            call_later=lambda *_: SimpleNamespace(cancel=lambda: None))
    targets = [mv.Discovered(f"tv-{i}", "cast", "TV", 0.0,
                             probe=(f"127.0.0.{i+1}", 8009)) for i in range(count)]
    monkeypatch.setattr(mv, "connect_probe", lambda *_: (True, 7, ""), raising=False)
    observer = mv.LocalObserver(clock=clock, rng=random.Random(0), source=lambda: targets,
                                publish=lambda **_: None, prober=service._thread_prober)
    return service, observer, targets


def test_refused_completion_recovers_both_slots_and_advances_to_other_receiver(monkeypatch):
    service, observer, _ = rig(monkeypatch)
    runtime = service._probe_runtime
    observer._probe_round()
    assert len(runtime.jobs) == 2
    runtime.finish(0)
    runtime.finish(1)
    observer._probe_round()
    assert len(runtime.jobs) == 4
    assert observer._edges["tv-0"].rtt_ms == 7
    assert observer._edges["tv-1"].rtt_ms == 7
    assert observer._probe_after == "tv-0"


def test_running_future_never_reclaimed_even_when_other_finishes(monkeypatch):
    service, observer, _ = rig(monkeypatch)
    runtime = service._probe_runtime
    observer._probe_round()
    assert runtime.jobs[0][0].set_running_or_notify_cancel()
    runtime.finish(1)
    observer._probe_round()
    assert len(runtime.jobs) == 3
    for _ in range(10):
        observer._probe_round()
    assert len(runtime.jobs) == 3
    assert not runtime.jobs[0][0].done()


def test_cancelled_before_start_and_expired_worker_are_not_unreachable(monkeypatch):
    service, observer, _ = rig(monkeypatch)
    runtime = service._probe_runtime
    observer._probe_round()
    assert runtime.jobs[0][0].cancel()
    runtime.finish(1, expired=True)
    observer._probe_round()
    assert len(runtime.jobs) == 4
    assert not observer._unreachable and not observer._edges


def test_refused_submission_is_unknown_not_receiver_failure(monkeypatch):
    service, observer, _ = rig(monkeypatch)
    runtime = service._probe_runtime
    runtime.refuse = True
    observer._probe_round()
    assert not observer._probing and not observer._unreachable and not observer._edges
    runtime.refuse = False
    observer._probe_round()
    assert len(runtime.jobs) == 2


def test_duplicate_delivery_cannot_free_new_attempt_or_replace_evidence(monkeypatch):
    service, observer, _ = rig(monkeypatch, count=1)
    queue, runtime = service._loop, service._probe_runtime
    queue.refuse = False
    observer._probe_round()
    runtime.finish(0)
    old_delivery = queue.callbacks.pop()
    observer._probe_round()  # fallback reaps the finished future before the queued callback
    assert len(runtime.jobs) == 2
    old_delivery()
    observer._probe_round()
    assert len(runtime.jobs) == 2 and len(observer._probing) == 1
    monkeypatch.setattr(mv, "connect_probe", lambda *_: (False, None, "timeout"))
    runtime.finish(1)
    queue.callbacks.pop()()
    assert observer._unreachable == {"tv-0"}
    old_delivery()
    assert observer._unreachable == {"tv-0"}


def test_replaced_endpoint_never_accepts_old_terminal_evidence(monkeypatch):
    service, observer, targets = rig(monkeypatch, count=1)
    runtime = service._probe_runtime
    observer._probe_round()
    targets[:] = [mv.Discovered("tv-0", "cast", "TV", 0.0, probe=("127.0.0.9", 8009))]
    runtime.finish(0)
    observer._probe_round()
    assert len(runtime.jobs) == 2 and not observer._edges
    runtime.finish(1)
    observer._probe_round()
    assert observer._edges["tv-0"].rtt_ms == 7


def test_retired_generation_drops_delivery(monkeypatch):
    service, observer, _ = rig(monkeypatch, count=1)
    service._loop.refuse = False
    observer._probe_round()
    service._probe_runtime.finish(0)
    old_queue = service._loop
    service._loop = Queue()
    old_queue.callbacks.pop()()
    assert not observer._edges
