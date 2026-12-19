"""Deterministic overload and retired-generation input regressions; no sockets."""
import threading
from types import SimpleNamespace

import mesh_service as svc


class Queue:
    def __init__(self):
        self.refuse = False
        self.attempts = 0
        self.callbacks = []

    def call_soon_threadsafe(self, callback):
        self.attempts += 1
        if self.refuse:
            return False
        self.callbacks.append(callback)
        return True


def rig():
    service = object.__new__(svc.MeshService)
    service._input_lock = threading.Lock()
    service._pending_clients = None
    service._pending_discovery = None
    service._loop = Queue()
    service.state = "running"
    service._screens = []
    updates, refreshes = [], []
    service.replicator = SimpleNamespace(update=lambda **kw: updates.append(kw))
    service.observer = SimpleNamespace(changed=lambda: refreshes.append(True))
    return service, updates, refreshes


def screen(name):
    return {"id": "screen1", "name": name, "ready": True}


def test_refused_roster_admission_can_retry_and_coalesce_latest():
    service, updates, refreshes = rig()
    queue = service._loop
    queue.refuse = True
    service.set_clients([], [screen("refused")])
    assert not queue.callbacks and not updates
    queue.refuse = False
    for n in range(100):
        service.set_clients([], [screen(str(n))])
    assert queue.attempts == 2 and len(queue.callbacks) == 1
    queue.callbacks.pop()()
    assert service._screens == [screen("99")]
    assert len(updates) == len(refreshes) == 1
    assert service._pending_clients is None


def test_discovery_burst_uses_only_one_admission():
    service, _, refreshes = rig()
    queue = service._loop
    for _ in range(1000):
        service.discovery_changed()
    assert queue.attempts == 1 and len(queue.callbacks) == 1
    queue.callbacks.pop()()
    assert len(refreshes) == 1
    service.discovery_changed()
    assert queue.attempts == 2 and len(queue.callbacks) == 1


def test_discovery_refusal_does_not_latch():
    service, _, refreshes = rig()
    queue = service._loop
    queue.refuse = True
    service.discovery_changed()
    queue.refuse = False
    service.discovery_changed()
    assert queue.attempts == 2 and len(queue.callbacks) == 1
    queue.callbacks.pop()()
    assert len(refreshes) == 1


def test_retired_discovery_callback_cannot_refresh_new_observer():
    service, _, refreshes = rig()
    old = service._loop
    service.discovery_changed()
    service._loop = Queue()
    service.discovery_changed()
    old.callbacks.pop()()
    assert not refreshes
    service._loop.callbacks.pop()()
    assert len(refreshes) == 1


def test_stopped_generation_discards_pending_callbacks():
    service, updates, refreshes = rig()
    queue = service._loop
    service.set_clients([], [screen("old")])
    service.discovery_changed()
    service.state = "stopped"
    for callback in queue.callbacks:
        callback()
    assert not updates and not refreshes
