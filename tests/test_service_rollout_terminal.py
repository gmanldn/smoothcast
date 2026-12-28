"""The durable intent must survive out-of-sequence terminal writes."""
from contextlib import contextmanager

import pytest

from service_rollout import LoadedService, Request
from service_rollout_journal import Journal, Receipt, RecoveryProof
from service_rollout_owner import JournalledOwner


class Manager:
    def __init__(self):
        self.fail_replace = False
        self.fail_restore = False

    @contextmanager
    def fence(self):
        yield self

    def replace(self, request):
        if self.fail_replace:
            raise OSError("ambiguous replacement")

    def restore(self, request):
        if self.fail_restore:
            raise OSError("ambiguous restoration")

    def recovery_proof(self, intent):
        return RecoveryProof(intent.serial, intent.service, intent.candidate_sha,
                             "new-birth", True, True, True)


@pytest.fixture
def world(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    journal = Journal(directory / "mesh.sqlite", "mesh")
    journal.initialise()
    manager = Manager()
    request = Request(LoadedService("mesh", "a" * 40, "old-birth"), "b" * 40, "1")
    return journal, manager, JournalledOwner(journal, manager), request


@pytest.mark.parametrize("stage,phase", [
    ("intent", "committed"), ("intent", "rolled_back"),
    ("replaced", "cancelled"), ("replaced", "rolled_back"),
    ("restored", "committed"), ("restored", "cancelled"),
    ("replace_error", "committed"), ("replace_error", "cancelled"),
    ("restore_error", "rolled_back"), ("restore_error", "committed"),
])
def test_out_of_sequence_terminal_write_preserves_pending_intent(world, stage, phase):
    journal, manager, owner, request = world
    with owner.reserve(request) as tx:
        assert tx.record("intent")
        if stage == "replace_error":
            manager.fail_replace = True
            with pytest.raises(OSError, match="ambiguous replacement"):
                tx.replace()
        elif stage != "intent":
            tx.replace()
        if stage == "restore_error":
            manager.fail_restore = True
            with pytest.raises(OSError, match="ambiguous restoration"):
                tx.restore()
        elif stage == "restored":
            tx.restore()
        assert tx.record(phase) is False
        assert journal.read() == Receipt(1, "intent", tx.intent)
    with owner.reserve(request) as replay:
        assert replay is None


@pytest.mark.parametrize("phase", ["committed", "rolled_back", "cancelled"])
def test_valid_terminal_order_can_settle(world, phase):
    journal, _, owner, request = world
    with owner.reserve(request) as tx:
        assert tx.record("intent")
        if phase != "cancelled":
            tx.replace()
        if phase == "rolled_back":
            tx.restore()
        assert tx.record(phase)
        assert journal.read() == Receipt(1, phase, tx.intent)


def test_ambiguous_replacement_can_only_settle_through_recovery(world):
    journal, manager, owner, request = world
    manager.fail_replace = True
    with owner.reserve(request) as tx:
        assert tx.record("intent")
        with pytest.raises(OSError):
            tx.replace()
        assert not tx.record("committed")
    assert owner.recover().state == "committed"
    assert journal.read().phase == "committed"
