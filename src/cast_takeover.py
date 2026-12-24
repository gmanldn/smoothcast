"""Pure per-TV takeover policy for a stuck cast (#8818 slice 1), on top of cast_intent.

No threads, I/O or receiver access. Every event returns the effects the caller
must carry out, in order; ``tick`` applies the deadlines ``next_deadline`` names.

Rules:
  * a second cast is never refused: it waits as "next up" (newest wins);
  * the current caster casting again replaces their own cast at once (``recast``);
  * a cast not confirmed PLAYING STUCK_AFTER s after it took the TV is stuck; the
    waiting cast takes over and the stuck one is primed (remembered by the caller);
  * replacing any current cast is a takeover and starts that TV's cooldown;
  * the primed cast takes the TV by itself only if the cast that holds it fails
    or is stopped. ``stop`` (the Stop control) clears everything instead.

Caller contract:
  * START: propose a fresh Intent (new sequence, same command_id) to IntentReducer,
    then ``dispatched``. If any earlier cast still holds the dispatch slot, advance
    the receiver generation and ``jump`` it first. The same applies to the Stop
    intent after ``stop``. Never resend an old intent.
  * ``failed`` means positively known to have failed. A timeout or lost ACK is
    UNCERTAIN to the reducer and left to the stuck rule here.
  * Outcomes (``confirmed``/``failed``/``stopped``/``ended``) name the Cast handle
    from START. ``ready``/``preparation_failed`` name the admitted Intent.
  * Keep preparing while ``holds(intent)`` is true, not while the reducer says so:
    proposing the newer cast supersedes the primed one there.
  * A waiting cast is not proposed to the reducer before its START, so controls
    for the current cast keep working. Stop, pause and volume never ask this
    policy for permission.
  * RECONCILE: an old cast reported PLAYING. Re-read the receiver; only if it
    really shows that cast, restore ``effect.cast``, or stop it when
    ``effect.cast`` is None. Never resend blindly: while the current cast's own
    dispatch has not settled, send nothing for it, fence the late status and wait
    for that outcome. Restoring it afterwards takes a fresh Intent under a new
    receiver generation.
  * DISCARD: release that cast's preparation and remove its card.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count
from threading import Lock

from cast_intent import CAST_NOW, MAX_TARGETS, Intent

STUCK_AFTER = 10.0
COOLDOWN = 15.0
PRIMED_TTL = 600.0

START = "start"
DISCARD = "discard"
RECONCILE = "reconcile"
CAPACITY = "capacity"


@dataclass(frozen=True)
class Cast:
    """One attempt to put an admitted intent on its TV; outcomes must match it."""

    intent: Intent
    attempt: int


@dataclass(frozen=True)
class Effect:
    kind: str
    cast: Cast | None = None
    displaced: Cast | None = None    # START: the cast it takes the TV from
    primed: bool = False             # START: displaced was stuck and stays primed
    late: Cast | None = None         # RECONCILE: the old cast that reported PLAYING


@dataclass(frozen=True)
class View:
    """What the surfaces show for one TV. Durations are seconds remaining."""

    current: Cast | None = None
    playing: bool = False
    stuck: bool = False
    waiting: Intent | None = None
    takeover_in: float = 0.0
    primed: Intent | None = None
    play_now: bool = False
    primed_expires_in: float = 0.0
    cooldown_in: float = 0.0


@dataclass
class _Slot:
    cast: Cast
    since: float = 0.0       # current: took the TV; primed: parked
    ready: bool = False
    playing: bool = False
    fallback: bool = False   # primed: may still take the TV after a failure


@dataclass
class _Tv:
    current: _Slot | None = None
    waiting: _Slot | None = None
    primed: _Slot | None = None
    cooldown_until: float = 0.0


class TakeoverPolicy:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 max_targets: int = MAX_TARGETS) -> None:
        if type(max_targets) is not int or not 1 <= max_targets <= MAX_TARGETS:
            raise ValueError("invalid target capacity")
        self._clock = clock
        self._max_targets = max_targets
        self._attempts = count(1)
        self._tvs: dict[tuple[str, str], _Tv] = {}
        self._lock = Lock()

    # -- events ---------------------------------------------------------------
    def admit(self, intent: Intent) -> tuple[Effect, ...]:
        """Accept a Cast. A repeated command_id that is still held is ignored."""
        if intent.kind != CAST_NOW or not intent.target_id:
            raise ValueError("only a targeted Cast Now can be admitted")

        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            if any(slot.cast.intent.command_id == intent.command_id for slot in _held(tv)):
                return
            _drop(tv.waiting, out)
            tv.waiting = _Slot(self._new_cast(intent))

        return self._event(intent.room_id, intent.target_id, apply, create=True)

    def recast(self, intent: Intent) -> tuple[Effect, ...]:
        """The current caster casts again: no wait and no cooldown. A waiting cast keeps
        its deadline, so recasting an unconfirmed cast cannot starve it."""
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            old = tv.current
            slot = _Slot(self._new_cast(intent))
            since = now if old is None or old.playing else old.since
            _drop(old, out)
            self._start(tv, slot, now, out, displaced=old.cast if old else None)
            slot.since = since

        return self._event(intent.room_id, intent.target_id, apply, create=True)

    def release(self, room_id: str, target_id: str) -> tuple[Effect, ...]:
        """Something outside the policy took the TV: forget current and waiting; the
        primed cast is from then on only offered."""
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            _drop(tv.current, out)
            _drop(tv.waiting, out)
            tv.current = tv.waiting = None
            if tv.primed is not None:  # no later cast's failure brings it back
                tv.primed.fallback = False

        return self._event(room_id, target_id, apply)

    def discard_primed(self, room_id: str, target_id: str) -> tuple[Effect, ...]:
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            _drop(tv.primed, out)
            tv.primed = None

        return self._event(room_id, target_id, apply)

    def tick(self, room_id: str, target_id: str) -> tuple[Effect, ...]:
        return self._event(room_id, target_id, lambda tv, now, out: None)

    def confirmed(self, cast: Cast) -> tuple[Effect, ...]:
        """The receiver confirmed PLAYING for this attempt."""
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            # A takeover already due happens first: a confirmation arriving on
            # or after the deadline is late, even if no tick has run yet.
            self._advance(tv, now, out)
            if tv.current is not None and tv.current.cast == cast:
                tv.current.playing = True
            else:
                out.append(Effect(RECONCILE, tv.current.cast if tv.current else None,
                                  late=cast))

        return self._event(cast.intent.room_id, cast.intent.target_id, apply)

    def failed(self, cast: Cast) -> tuple[Effect, ...]:
        """This attempt's LOAD failed. For any other attempt it changes nothing."""
        return self._finish(cast, fall_back=True)

    def stopped(self, cast: Cast) -> tuple[Effect, ...]:
        """This cast alone was stopped (withdrawn, or stopped at the TV itself)."""
        return self._finish(cast, fall_back=True)

    def ended(self, cast: Cast) -> tuple[Effect, ...]:
        """It played to the end: the primed cast is then offered, never started."""
        return self._finish(cast, fall_back=False)

    def stop(self, room_id: str, target_id: str) -> tuple[Effect, ...]:
        """The Stop control: never gated by cooldown, and nothing starts after it."""
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            for slot in _held(tv):
                _drop(slot, out)
            tv.current = tv.waiting = tv.primed = None

        return self._event(room_id, target_id, apply)

    def ready(self, intent: Intent) -> tuple[Effect, ...]:
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            for slot in _held(tv):
                if slot.cast.intent == intent:
                    slot.ready = True

        return self._event(intent.room_id, intent.target_id, apply)

    def preparation_failed(self, intent: Intent) -> tuple[Effect, ...]:
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            if tv.current is not None and tv.current.cast.intent == intent:
                self._vacate(tv, now, out, fall_back=True)
            elif tv.waiting is not None and tv.waiting.cast.intent == intent:
                _drop(tv.waiting, out)
                tv.waiting = None
            elif tv.primed is not None and tv.primed.cast.intent == intent:
                _drop(tv.primed, out)
                tv.primed = None

        return self._event(intent.room_id, intent.target_id, apply)

    def play_now(self, room_id: str, target_id: str) -> tuple[Effect, ...]:
        """Queue the ready primed cast as "next up"; the cooldown still applies."""
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            if tv.primed is not None and tv.primed.ready:
                _drop(tv.waiting, out)
                tv.waiting, tv.primed = tv.primed, None

        return self._event(room_id, target_id, apply)

    # -- queries --------------------------------------------------------------
    def holds(self, intent: Intent) -> bool:
        """True while this cast is current, waiting or primed (and not expired)."""
        with self._lock:
            tv = self._tvs.get((intent.room_id, intent.target_id))
            if tv is None:
                return False
            now = self._clock()
            return any(slot.cast.intent == intent for slot in _held(tv)
                       if not (slot is tv.primed and now >= slot.since + PRIMED_TTL))

    def view(self, room_id: str, target_id: str) -> View:
        with self._lock:
            tv = self._tvs.get((room_id, target_id))
            if tv is None:
                return View()
            now = self._clock()
            current, waiting, primed = tv.current, tv.waiting, tv.primed
            if primed is not None and now >= primed.since + PRIMED_TTL:
                primed = None
            return View(
                current=current.cast if current else None,
                playing=current is not None and current.playing,
                stuck=(current is not None and not current.playing
                       and now >= current.since + STUCK_AFTER),
                waiting=waiting.cast.intent if waiting else None,
                takeover_in=max(0.0, _takeover_at(tv) - now) if waiting else 0.0,
                primed=primed.cast.intent if primed else None,
                play_now=primed is not None and primed.ready,
                primed_expires_in=primed.since + PRIMED_TTL - now if primed else 0.0,
                cooldown_in=max(0.0, tv.cooldown_until - now),
            )

    def next_deadline(self, room_id: str, target_id: str) -> float | None:
        """Clock time at which ``tick`` must next run for this TV, if any."""
        with self._lock:
            tv = self._tvs.get((room_id, target_id))
            if tv is None:
                return None
            due = []
            if tv.waiting is not None:
                due.append(_takeover_at(tv))
            if tv.primed is not None:
                due.append(tv.primed.since + PRIMED_TTL)
            return min(due, default=None)

    # -- internals ------------------------------------------------------------
    def _new_cast(self, intent: Intent) -> Cast:
        return Cast(intent, next(self._attempts))

    def _event(self, room_id: str, target_id: str,
               apply: Callable[[_Tv, float, list[Effect]], None], *,
               create: bool = False) -> tuple[Effect, ...]:
        with self._lock:
            key = (room_id, target_id)
            now = self._clock()
            tv = self._tvs.get(key)
            if tv is None:
                if create and len(self._tvs) >= self._max_targets:
                    self._sweep(now)
                    if len(self._tvs) >= self._max_targets:
                        return (Effect(CAPACITY),)
                tv = _Tv()          # kept below only if it has something to remember
            out: list[Effect] = []
            if tv.primed is not None and now >= tv.primed.since + PRIMED_TTL:
                _drop(tv.primed, out)
                tv.primed = None
            apply(tv, now, out)
            self._advance(tv, now, out)
            if _held(tv) or now < tv.cooldown_until:
                self._tvs[key] = tv       # idle does not forget a running cooldown
            else:
                self._tvs.pop(key, None)
            return tuple(out)

    def _sweep(self, now: float) -> None:
        for key, tv in list(self._tvs.items()):
            if not _held(tv) and now >= tv.cooldown_until:
                del self._tvs[key]

    def _advance(self, tv: _Tv, now: float, out: list[Effect]) -> None:
        waiting = tv.waiting
        if waiting is None or (tv.current is not None and now < _takeover_at(tv)):
            return
        old, tv.waiting = tv.current, None
        if old is None:
            self._start(tv, waiting, now, out)
            return
        tv.cooldown_until = now + COOLDOWN
        stuck = not old.playing
        self._start(tv, waiting, now, out, displaced=old.cast, primed=stuck)
        if stuck:
            _drop(tv.primed, out)
            old.since, old.fallback = now, True
            tv.primed = old
        else:
            _drop(old, out)

    def _start(self, tv: _Tv, slot: _Slot, now: float, out: list[Effect], *,
               displaced: Cast | None = None, primed: bool = False) -> None:
        # A fresh attempt fences every outcome still owed to an earlier one.
        slot.cast = self._new_cast(slot.cast.intent)
        slot.since, slot.playing, slot.fallback = now, False, False
        tv.current = slot
        out.append(Effect(START, slot.cast, displaced=displaced, primed=primed))

    def _finish(self, cast: Cast, *, fall_back: bool) -> tuple[Effect, ...]:
        def apply(tv: _Tv, now: float, out: list[Effect]) -> None:
            if tv.current is not None and tv.current.cast == cast:
                self._vacate(tv, now, out, fall_back=fall_back)

        return self._event(cast.intent.room_id, cast.intent.target_id, apply)

    def _vacate(self, tv: _Tv, now: float, out: list[Effect], *, fall_back: bool) -> None:
        """The current cast is gone: a waiting cast wins over the primed one."""
        _drop(tv.current, out)
        tv.current = None
        primed = tv.primed
        if primed is not None and not fall_back:
            primed.fallback = False
        elif primed is not None and primed.fallback and tv.waiting is None:
            tv.primed = None
            self._start(tv, primed, now, out)


def _held(tv: _Tv) -> list[_Slot]:
    return [slot for slot in (tv.current, tv.waiting, tv.primed) if slot is not None]


def _drop(slot: _Slot | None, out: list[Effect]) -> None:
    if slot is not None:
        out.append(Effect(DISCARD, slot.cast))


def _takeover_at(tv: _Tv) -> float:
    """When a waiting cast may replace the current one."""
    current = tv.current
    stuck_at = 0.0 if current is None or current.playing else current.since + STUCK_AFTER
    return max(stuck_at, tv.cooldown_until)
