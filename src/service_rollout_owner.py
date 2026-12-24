"""Bind the rollout executor to its durable journal and owner lifecycle fence.

An independently supervised service implements LifecycleOwner. Its fence must
exclude every competing manager operation, including crash recovery, and its
adapter must positively verify actual process ownership and loaded code. This
bridge does not confer isolation on in-process services or grant media authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from threading import current_thread
from typing import ContextManager, Protocol

import service_lifecycle_fence
import service_rollout as rollout
from service_rollout_journal import Intent, Journal, Receipt, RecoveryProof


class Lifecycle(Protocol):
    def observe(self) -> rollout.Observation: ...
    def evidence(self, request: rollout.Request): ...
    def replace(self, request: rollout.Request) -> None: ...
    def restore(self, request: rollout.Request) -> None: ...
    def recovery_proof(self, intent: Intent) -> RecoveryProof: ...


class LifecycleOwner(Protocol):
    def fence(self) -> ContextManager[Lifecycle | None]:
        """Nonblocking exclusive service-manager authority; None means busy."""
        ...


class _Transaction:
    def __init__(self, journal: Journal, lifecycle: Lifecycle, request: rollout.Request, intent: Intent):
        self.journal, self.lifecycle, self.request, self.intent = journal, lifecycle, request, intent
        self.active = True
        self._owner_thread = current_thread()
        self._replace_attempted = False
        self._restore_attempted = False
        self._replace_completed = False
        self._restore_completed = False

    def _check(self, *, pending=False):
        if not self.active:
            raise RuntimeError("service lifecycle fence released")
        if current_thread() is not self._owner_thread:
            raise RuntimeError("service transaction belongs to the reserving thread")
        if pending and self.journal.read() != Receipt(self.intent.serial, "intent", self.intent):
            raise RuntimeError("service mutation has no exact durable intent")

    def observe(self):
        self._check()
        return self.lifecycle.observe()

    def evidence(self):
        self._check()
        return self.lifecycle.evidence(self.request)

    def record(self, phase):
        self._check()
        # A terminal receipt must not erase unresolved intent after an
        # ambiguous manager effect or before the required effect occurred.
        if ((phase == "cancelled" and self._replace_attempted)
                or (phase == "committed" and (not self._replace_completed or self._restore_attempted))
                or (phase == "rolled_back" and not self._restore_completed)):
            return False
        return self.journal.record(self.intent, phase)

    def replace(self):
        self._check(pending=True)
        if self._replace_attempted:
            raise RuntimeError("service replacement already attempted")
        # Consume the attempt before calling the manager: an exception may
        # follow a successful effect, so retrying is not safe.
        self._replace_attempted = True
        self.lifecycle.replace(self.request)
        self._replace_completed = True

    def restore(self):
        self._check(pending=True)
        if not self._replace_attempted or self._restore_attempted:
            raise RuntimeError("service restoration out of sequence or already attempted")
        self._restore_attempted = True
        self.lifecycle.restore(self.request)
        self._restore_completed = True


class NativeLifecycleOwner:
    """Concrete OS-backed fence; the supplied lifecycle factory owns manager I/O."""

    def __init__(self, journal: Journal, factory):
        self.journal, self.factory = journal, factory

    @contextmanager
    def fence(self):
        with service_lifecycle_fence.reserve(self.journal.path.parent, self.journal.service) as owned:
            yield self.factory() if owned else None


class JournalledOwner:
    @classmethod
    def native(cls, journal: Journal, factory):
        """Bind the exact same durable journal and native fence to the executor."""
        return cls(journal, NativeLifecycleOwner(journal, factory))

    def __init__(self, journal: Journal, owner: LifecycleOwner):
        self.journal, self.owner = journal, owner

    @contextmanager
    def reserve(self, request: rollout.Request):
        with self.owner.fence() as lifecycle:
            if lifecycle is None or request.previous.service != self.journal.service:
                yield None
                return
            current = self.journal.read()
            serial = current.serial + 1
            if current.phase == "intent" or request.operation != str(serial):
                yield None
                return
            intent = Intent(self.journal.service, serial, request.previous.sha,
                            request.previous.instance, request.candidate)
            tx = _Transaction(self.journal, lifecycle, request, intent)
            try:
                yield tx
            finally:
                tx.active = False

    def recover(self) -> rollout.Outcome:
        """Observe an unresolved intent under the same fence; never guess a process to stop."""
        try:
            with self.owner.fence() as lifecycle:
                if lifecycle is None:
                    return rollout.Outcome("deferred", "reservation_refused")
                current = self.journal.read()
                if current.phase != "intent":
                    return rollout.Outcome("deferred", "no_pending_intent")
                proof = lifecycle.recovery_proof(current.intent)
                if not self.journal.reconcile(current.intent, proof):
                    return rollout.Outcome("recovery", "recovery_proof_unconfirmed")
                settled = self.journal.read()
                if settled.intent != current.intent or settled.phase not in ("committed", "rolled_back"):
                    return rollout.Outcome("recovery", "recovery_journal_unconfirmed")
                return rollout.Outcome(settled.phase, "verified_recovery")
        except Exception:  # noqa: BLE001 - uncertainty must retain the recovery obligation
            return rollout.Outcome("recovery", "owner_state_unconfirmed")
