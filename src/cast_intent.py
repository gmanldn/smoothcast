"""Pure latest-intent-wins reducer for per-target cast intent (MESH2-10, #1242 slice 1).

GTK-free: no worker threads, no I/O and no receiver access. State transitions
are serialized by a short in-memory lock. The pnode assigns a
monotonic intent sequence per target; this module decides, for a new intent,
whether it dispatches, coalesces into an undispatched preparation, supersedes
older undispatched work, or is stale. Callers own execution and reconciliation
(#1233): a receiver action already dispatched is never undone by a later intent.

Rules (from #1242):
  * key by (room_id, target_id); queue edits key by (room_id, "queue") and are independent.
  * explicit Cast Now supersedes an older *undispatched* preparation for the target.
  * Stop invalidates earlier same-target work.
  * seek and volume coalesce only within the same session generation.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock

CAST_NOW = "cast_now"
STOP = "stop"
SEEK = "seek"
VOLUME = "volume"
QUEUE = "queue"
_TARGET_KINDS = (CAST_NOW, STOP, SEEK, VOLUME)
_COALESCING = (SEEK, VOLUME)

DISPATCH = "dispatch"
COALESCE = "coalesce"
SUPERSEDE = "supersede"
INDEPENDENT = "independent"
STALE = "stale"
BLOCKED = "blocked"
CAPACITY = "capacity"
CONFIRMED = "confirmed"
FAILED = "failed"
UNCERTAIN = "uncertain"
MAX_TARGETS = 1024


@dataclass(frozen=True)
class Intent:
    room_id: str
    kind: str
    command_id: str
    target_id: str = ""
    session_id: str = ""
    term: int = 0
    sequence: int = 0        # monotonic per target, assigned at the pnode


@dataclass(frozen=True)
class Decision:
    action: str
    intent: Intent
    superseded: Intent | None = None


@dataclass
class _Target:
    dispatched: Intent | None = None
    uncertain: bool = False
    pending: Intent | None = None
    watermark: tuple[int, int] = (-1, -1)
    lifecycle: Intent | None = None


class IntentReducer:
    """Latest-intent-wins state machine over per-target intent sequences."""

    def __init__(self, *, max_targets: int = MAX_TARGETS) -> None:
        if type(max_targets) is not int or not 1 <= max_targets <= MAX_TARGETS:
            raise ValueError("invalid target capacity")
        self._max_targets = max_targets
        self._targets: dict[tuple[str, str], _Target] = {}
        self._lock = Lock()

    def propose(self, intent: Intent) -> Decision:
        """Record a new intent and report what the caller should do with it."""
        if intent.kind == QUEUE:
            return Decision(INDEPENDENT, intent)
        if intent.kind not in _TARGET_KINDS:
            raise ValueError(f"unknown intent kind: {intent.kind!r}")
        if not intent.target_id:
            raise ValueError("target intents require a target_id")
        if (type(intent.term) is not int or intent.term < 0
                or type(intent.sequence) is not int or intent.sequence < 0):
            raise ValueError("invalid intent term or sequence")
        with self._lock:
            return self._propose_locked(intent)

    def _propose_locked(self, intent: Intent) -> Decision:
        key = (intent.room_id, intent.target_id)
        target = self._targets.get(key)
        if target is None:
            if len(self._targets) >= self._max_targets:
                return Decision(CAPACITY, intent)
            target = self._targets[key] = _Target()
        position = (intent.term, intent.sequence)
        if position <= target.watermark:
            return Decision(STALE, intent)
        # A later seek/volume is not a later Cast Now or Stop. In particular,
        # a delayed control from the old session must never cancel preparation
        # of the replacement or resurrect a stopped session.
        if intent.kind in _COALESCING:
            lifecycle = target.lifecycle
            if lifecycle is not None and (
                lifecycle.kind == STOP or lifecycle.term != intent.term
                or lifecycle.session_id != intent.session_id
                or target.pending == lifecycle
            ):
                return Decision(BLOCKED, intent)
        else:
            target.lifecycle = intent
        target.watermark = position
        superseded = None
        action = DISPATCH
        if target.pending is not None:
            if (intent.kind in _COALESCING and target.pending.kind == intent.kind
                    and target.pending.session_id == intent.session_id
                    and target.pending.term == intent.term):
                action = COALESCE
            else:
                action = SUPERSEDE
            superseded = target.pending
        target.pending = intent
        return Decision(action, intent, superseded)

    def dispatched(self, intent: Intent) -> bool:
        """Claim the current pending intent immediately before receiver dispatch.

        This transition is atomic with proposal/settlement. Callers must
        not send when it returns False. External authority and receiver
        ownership checks remain mandatory; this is only a local intent fence.
        """
        with self._lock:
            target = self._targets.get((intent.room_id, intent.target_id))
            if (target is None or target.pending != intent
                    or target.dispatched is not None):
                return False
            target.pending = None
            target.dispatched = intent
            target.uncertain = False
            return True

    def settled(self, intent: Intent, *, outcome: str = CONFIRMED) -> bool:
        """Record an exact dispatch outcome; an ambiguous effect keeps its fence.

        FAILED means positively known not to have established the intended
        receiver state, not a timeout or missing ACK. A late ordinary callback
        cannot clear UNCERTAIN; the executor must reconcile receiver state.
        """
        if outcome not in (CONFIRMED, FAILED, UNCERTAIN):
            raise ValueError("invalid receiver outcome")
        with self._lock:
            target = self._targets.get((intent.room_id, intent.target_id))
            if target is None or target.dispatched != intent or target.uncertain:
                return False
            if outcome == UNCERTAIN:
                target.uncertain = True
            else:
                self._complete_locked(target, intent, outcome)
            return True

    def reconcile(self, intent: Intent, *, outcome: str) -> bool:
        """Resolve only the exact uncertain dispatch after external proof.

        The caller must already have fenced ownership, ruled out a late effect
        and established the actual receiver outcome. No I/O or authority is
        supplied by this local reducer. Never retry an ambiguous physical send.
        """
        if outcome not in (CONFIRMED, FAILED):
            raise ValueError("reconciliation requires a proven terminal outcome")
        with self._lock:
            target = self._targets.get((intent.room_id, intent.target_id))
            if target is None or target.dispatched != intent or not target.uncertain:
                return False
            self._complete_locked(target, intent, outcome)
            return True

    def jump(self, intent: Intent) -> bool:
        """Set aside a sent but unconfirmed Cast Now so a newer command can dispatch.

        Only for the takeover policy (#8818): the exact dispatched cast, and
        only while a newer Cast Now or Stop is pending. It frees the slot of an
        UNCERTAIN cast too, without claiming any outcome. Afterwards
        settled()/reconcile() refuse the jumped intent and it stays STALE.

        This is NOT proof that the old LOAD cannot still land. The caller owns:
        a receiver generation advanced before the next send, never a second
        send of the jumped intent, and on a late landing re-reading the
        receiver and restoring the newest admitted command.
        """
        with self._lock:
            target = self._targets.get((intent.room_id, intent.target_id))
            if (target is None or target.dispatched != intent or intent.kind != CAST_NOW
                    or target.pending is None
                    or target.pending.kind not in (CAST_NOW, STOP)):
                return False
            target.dispatched = None
            target.uncertain = False
            return True

    @staticmethod
    def _complete_locked(target: _Target, intent: Intent, outcome: str) -> None:
        target.dispatched = None
        target.uncertain = False
        if outcome == FAILED and target.lifecycle == intent:
            # The failed cast cannot establish a usable session. Remove only
            # controls queued behind that lifecycle, never a newer Cast/Stop.
            target.pending = None
            target.lifecycle = Intent(intent.room_id, STOP, intent.command_id,
                                      intent.target_id, intent.session_id,
                                      intent.term, intent.sequence)

    def uncertain_for(self, room_id: str, target_id: str) -> Intent | None:
        with self._lock:
            target = self._targets.get((room_id, target_id))
            return target.dispatched if target is not None and target.uncertain else None

    def pending_for(self, room_id: str, target_id: str) -> Intent | None:
        with self._lock:
            target = self._targets.get((room_id, target_id))
            return target.pending if target is not None else None

    def dispatched_for(self, room_id: str, target_id: str) -> Intent | None:
        with self._lock:
            target = self._targets.get((room_id, target_id))
            return target.dispatched if target is not None else None

    def preparation_is_current(self, intent: Intent) -> bool:
        """Cooperative cancellation fence for off-thread preparation.

        A True result is not permission to send: claim dispatch atomically
        afterwards and check external authority and receiver ownership.
        """
        with self._lock:
            target = self._targets.get((intent.room_id, intent.target_id))
            return target is not None and target.pending == intent

    def cancel_preparation(self, intent: Intent) -> bool:
        """Cancel only the exact pending intent, retaining its replay fence.

        Already dispatched effects must be reconciled, not cancelled here.
        A cancelled lifecycle intent does not establish a new active session.
        """
        with self._lock:
            target = self._targets.get((intent.room_id, intent.target_id))
            if target is None or target.pending != intent:
                return False
            target.pending = None
            if target.lifecycle == intent:
                # Fail closed for subsequent controls until a new lifecycle
                # command establishes the intended session.
                target.lifecycle = Intent(intent.room_id, STOP, intent.command_id,
                                          intent.target_id, intent.session_id,
                                          intent.term, intent.sequence)
            return True
