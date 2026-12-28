"""Integrated executor and durable journal under one owner fence."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import service_rollout as sr
from service_rollout_journal import Intent, Journal, Receipt, RecoveryProof
from service_rollout_owner import JournalledOwner
from upgrade_service_plan import ServiceStep

OLD, NEW, NEXT = (c * 40 for c in "abc")
FIRST = Intent("mesh", 1, OLD, "old-birth", NEW)


class Lifecycle:
    def __init__(self):
        self.current = sr.LoadedService("mesh", OLD, "old-birth")
        self.locked = False
        self.events = []
        self.fail = False
        self.owned = True

    @contextmanager
    def fence(self):
        if self.locked:
            yield None
            return
        self.locked = True
        try:
            yield self
        finally:
            self.locked = False

    def observe(self):
        assert self.locked
        return sr.Observation(self.current, True, True)

    def evidence(self, request):
        assert self.locked
        return ServiceStep(request.candidate, "control", True, True, True,
                           False, True, False, service="mesh")

    def replace(self, request):
        assert self.locked and self.current == request.previous
        self.events.append("replace")
        self.current = sr.LoadedService("mesh", request.candidate, "new-" + request.operation)
        if self.fail:
            raise OSError("manager failed after replacement")

    def restore(self, request):
        assert self.locked and self.current.sha == request.candidate
        self.events.append("restore")
        self.current = sr.LoadedService("mesh", request.previous.sha, "restored-" + request.operation)

    def recovery_proof(self, intent):
        assert self.locked
        return RecoveryProof(intent.serial, self.current.service, self.current.sha,
                             self.current.instance, self.owned, True, True)


@pytest.fixture
def world(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    journal = Journal(directory / "mesh.sqlite", "mesh")
    journal.initialise()
    manager = Lifecycle()
    return journal, manager, JournalledOwner(journal, manager)


def test_real_journal_commits_then_rejects_replay_and_rolls_back_only_target(world):
    journal, manager, owner = world
    first = sr.Request(manager.current, NEW, "1")
    assert sr.execute(owner, first).state == "committed"
    assert journal.read() == Receipt(1, "committed", FIRST)
    assert sr.execute(owner, first).state == "deferred"
    manager.fail = True
    second = sr.Request(manager.current, NEXT, "2")
    assert sr.execute(owner, second).state == "rolled_back"
    assert journal.read().phase == "rolled_back" and journal.read().serial == 2
    assert manager.current.sha == NEW
    assert manager.events == ["replace", "replace", "restore"]


def test_unresolved_intent_blocks_new_operations_until_owner_proves_recovery(world):
    journal, manager, owner = world
    assert journal.record(FIRST, "intent")
    manager.current = sr.LoadedService("mesh", NEW, "new-birth")
    next_request = sr.Request(manager.current, NEXT, "2")
    assert sr.execute(owner, next_request).state == "deferred"
    manager.owned = False
    assert owner.recover().state == "recovery"
    assert journal.read().phase == "intent"
    manager.owned = True
    assert owner.recover() == sr.Outcome("committed", "verified_recovery")
    assert sr.execute(owner, next_request).state == "committed"
    assert manager.events == ["replace"]


def test_fence_and_durable_intent_are_required_for_mutation(world):
    journal, manager, owner = world
    request = sr.Request(manager.current, NEW, "1")
    with manager.fence():
        assert sr.execute(owner, request).state == "deferred"
        assert owner.recover().state == "deferred"
    with owner.reserve(request) as tx:
        with pytest.raises(RuntimeError, match="durable intent"):
            tx.replace()
        assert tx.record("intent")
    with pytest.raises(RuntimeError, match="fence released"):
        tx.replace()
    assert manager.events == []
    assert journal.read().phase == "intent"


@pytest.mark.parametrize("operation", ["0", "2", "01", "other"])
def test_noncanonical_serial_cannot_mutate(world, operation):
    journal, manager, owner = world
    assert sr.execute(owner, sr.Request(manager.current, NEW, operation)).state == "deferred"
    assert journal.read().phase == "idle" and not manager.events


def test_missing_journal_does_not_reenrol_or_mutate(world):
    journal, manager, owner = world
    journal.path.unlink()
    assert sr.execute(owner, sr.Request(manager.current, NEW, "1")).state == "recovery"
    assert not journal.path.exists() and not manager.events


def test_pending_intent_does_not_authorise_repeated_replacement_or_restoration(world):
    journal, manager, owner = world
    request = sr.Request(manager.current, NEW, "1")
    with owner.reserve(request) as tx:
        assert tx.record("intent")
        with pytest.raises(RuntimeError, match="restoration out of sequence"):
            tx.restore()
        assert manager.events == []
        tx.replace()
        with pytest.raises(RuntimeError, match="replacement already attempted"):
            tx.replace()
        tx.restore()
        with pytest.raises(RuntimeError, match="restoration.*already attempted"):
            tx.restore()
        with pytest.raises(RuntimeError, match="replacement already attempted"):
            tx.replace()
        assert manager.events == ["replace", "restore"]
        assert tx.record("rolled_back")
    assert journal.read() == Receipt(1, "rolled_back", FIRST)


def test_ambiguous_replace_exception_consumes_attempt_without_clearing_intent(world):
    journal, manager, owner = world
    manager.fail = True
    request = sr.Request(manager.current, NEW, "1")
    with owner.reserve(request) as tx:
        assert tx.record("intent")
        with pytest.raises(OSError, match="manager failed"):
            tx.replace()
        with pytest.raises(RuntimeError, match="replacement already attempted"):
            tx.replace()
        assert journal.read() == Receipt(1, "intent", FIRST)
        assert manager.events == ["replace"]
    assert owner.recover() == sr.Outcome("committed", "verified_recovery")


def test_ambiguous_restore_exception_consumes_attempt_without_clearing_intent(world, monkeypatch):
    journal, manager, owner = world
    request = sr.Request(manager.current, NEW, "1")
    restore = manager.restore

    def ambiguous(request):
        restore(request)
        raise OSError("restore reply lost")

    monkeypatch.setattr(manager, "restore", ambiguous)
    with owner.reserve(request) as tx:
        assert tx.record("intent")
        tx.replace()
        with pytest.raises(OSError, match="restore reply lost"):
            tx.restore()
        with pytest.raises(RuntimeError, match="restoration.*already attempted"):
            tx.restore()
        assert journal.read() == Receipt(1, "intent", FIRST)
        assert manager.events == ["replace", "restore"]
    assert owner.recover() == sr.Outcome("rolled_back", "verified_recovery")


@pytest.mark.parametrize("method,phase", [
    ("observe", None), ("evidence", None), ("record", "cancelled"),
    ("replace", None), ("restore", None),
])
def test_foreign_thread_cannot_use_active_transaction(world, method, phase):
    from concurrent.futures import ThreadPoolExecutor

    journal, manager, owner = world
    request = sr.Request(manager.current, NEW, "1")
    with owner.reserve(request) as tx:
        assert tx.record("intent")
        # Restore would otherwise be a permitted effect after replacement.
        if method == "restore":
            tx.replace()
        before = list(manager.events)
        with ThreadPoolExecutor(max_workers=1) as pool:
            args = (phase,) if phase is not None else ()
            future = pool.submit(getattr(tx, method), *args)
            with pytest.raises(RuntimeError, match="reserving thread"):
                future.result(timeout=5)
        assert manager.events == before
        assert journal.read() == Receipt(1, "intent", FIRST)
        if method != "restore":
            tx.replace()
        tx.restore()
        assert tx.record("rolled_back")
    assert journal.read() == Receipt(1, "rolled_back", FIRST)
    assert manager.events == ["replace", "restore"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX lifecycle fence")
def test_native_owner_excludes_competing_manager_and_recovers_durable_intent(world):
    from service_lifecycle_fence import reserve

    journal, manager, _ = world
    created = []

    def factory():
        with reserve(journal.path.parent, journal.service) as available:
            assert available is False
        created.append(True)
        # The existing synthetic lifecycle's assertions model its manager fence;
        # this fixture now uses the actual OS fence rather than its own context.
        manager.locked = True
        return manager

    owner = JournalledOwner.native(journal, factory)
    request = sr.Request(manager.current, NEW, "1")
    with reserve(journal.path.parent, journal.service) as held:
        assert held is True
        assert sr.execute(owner, request).state == "deferred"
        assert owner.recover().state == "deferred"
    assert not created
    assert sr.execute(owner, request).state == "committed"
    assert journal.read() == Receipt(1, "committed", FIRST)
    second = Intent("mesh", 2, NEW, manager.current.instance, NEXT)
    assert journal.record(second, "intent")
    assert sr.execute(owner, sr.Request(manager.current, NEXT, "2")).state == "deferred"
    assert owner.recover() == sr.Outcome("rolled_back", "verified_recovery")
    assert journal.read() == Receipt(2, "rolled_back", second)
    with reserve(journal.path.parent, journal.service) as available:
        assert available is True
