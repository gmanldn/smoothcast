"""Headless owner half of the stuck-cast takeover (#8818 slice 2). GTK-free.

``HeadlessOwner`` mixin around ``cast_takeover.TakeoverPolicy``. A portal cast names
its caster; the same caster recasting, or a cast nobody is named for, loads at once
as before. A different caster waits as next up until the current cast is stuck or
confirmed (and the TV's cooldown is over). A stuck cast is *remembered*, not kept
preparing: it is prepared again from scratch, on Play now or by itself when the cast
that took the TV fails or is stopped at the TV; never after Stop. The failed caster's
message and "Try again" offer stay up beside the returned cast, and Try again is that
person's own new cast, under the same wait and cooldown rules.

The owner's load generation is the receiver fence: only outcomes of the current
generation reach the policy, and one worker sends LOADs serially, so RECONCILE
cannot arise here. Every method named ``*_locked`` runs under the owner's lock.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING, Any

import error_log
from cast_intent import CAST_NOW, Intent
from cast_takeover import DISCARD, PRIMED_TTL, START, Cast, TakeoverPolicy

_ROOM = "room"
_CORE = "core"
# Play now travels as a "recover" action: its tokens start above any recovery counter.
PLAY_NOW = 2**30
RETRY = 3 * 2**29  # the failed caster's Try again; recover tokens stay below 2**31
GONE = "That cast is no longer waiting."
BUSY = "Something else is using the TV or speaker now."


@dataclass(frozen=True)
class Caster:
    """Who asked for a cast: ``key`` is the private portal session, ``name`` is shown."""

    key: object
    name: str


@dataclass(frozen=True)
class _Request:
    media: str
    start: float
    caster: Caster


@dataclass(frozen=True)
class _Retry:
    media: str
    start: float
    caster: Caster
    number: int
    until: float


def timer(delay: float, work: Callable[[], object]) -> Callable[[], None]:
    """Run ``work`` after ``delay`` seconds; returns the cancel."""
    pending = threading.Timer(delay, work)
    pending.daemon = True
    pending.start()
    return pending.cancel


class TakeoverMixin:
    """Needs the owner's ``_lock``, ``_port``, ``_closing``, ``_play``, ``room``, ``on_change``."""

    if TYPE_CHECKING:
        _lock: threading.Lock
        _port: Any
        _closing: bool
        room: Any
        on_change: Callable[[], object] | None
        _play: Callable[..., dict]
        external: Any
        last_error: str

    def _init_takeover(self, clock: Callable[[], float], schedule) -> None:
        self._clock = clock
        self._schedule = schedule or timer
        self._takeover = TakeoverPolicy(clock=clock)
        self._requests: dict[str, _Request] = {}
        self._tracked: Cast | None = None  # the policy's cast behind the current LOAD
        self._tv = ""
        self._numbers = count(1)
        self._cancel_tick: Callable[[], None] | None = None
        self._retry: _Retry | None = None
        self._notice = ""  # the failure shown on the card while it is still ``last_error``
        self._returning = False  # the current LOAD is the automatic return, the failure kept

    def _cast_locked(self, port, media: str, start: float, caster: Caster) -> dict:
        state = self.room.snapshot()["playback"]
        if state["owner"] not in (None, _CORE):
            return self._play(port, media, start=start)  # refused as before: not ours
        target = getattr(port, "name", "") or "tv"
        if target != self._tv:
            self._clear_takeover_locked()
            self._tv = target
        self._run_locked(port, self._takeover.tick(_ROOM, target))
        if self._retry is not None and self._retry.caster.key == caster.key:
            self._forget_failure_locked()  # they are casting again
        if state["owner"] != _CORE or state["status"] == "idle":
            self._run_locked(port, self._takeover.release(_ROOM, target))
            self._tracked = None
        number = next(self._numbers)
        intent = Intent(_ROOM, CAST_NOW, f"cast-{number}", target, sequence=number)
        self._requests[intent.command_id] = _Request(media, start, caster)
        view = self._takeover.view(_ROOM, target)
        primed = self._requests.get(view.primed.command_id) if view.primed else None
        if primed is not None and primed.caster.key == caster.key:
            self._run_locked(port, self._takeover.discard_primed(_ROOM, target))  # they moved on
        current = self._requests.get(view.current.intent.command_id) if view.current else None
        event = (self._takeover.recast if current is not None and current.caster.key == caster.key
                 else self._takeover.admit)
        reply = self._run_locked(port, event(intent))
        if reply is None:
            wait = self._takeover.view(_ROOM, target).takeover_in
            error_log.log("Cast held: another person's cast is starting or has just taken the TV; "
                          f"it can take over in {wait:.0f} s.")
        return reply or {"accepted": True, "command": "play", "waiting": True}

    def _run_locked(self, port, effects) -> dict | None:
        """Carry out the policy's effects; the reply of the LOAD it started, if any."""
        reply = None
        for effect in effects:
            if effect.kind == DISCARD:
                self._requests.pop(effect.cast.intent.command_id, None)
            elif effect.kind == START:
                if effect.primed and effect.displaced is not None:  # remembered: nothing to prepare before Play now
                    self._takeover.ready(effect.displaced.intent)
                request = self._requests[effect.cast.intent.command_id]
                reply = self._play(port, request.media, start=request.start, cast=effect.cast)
                if not reply["accepted"]:
                    self._run_locked(port, self._takeover.ended(effect.cast))
                    self._tracked = None
        self._arm_tick_locked()
        return reply

    def _track_locked(self, media: str, cast: Cast | None) -> None:
        """Every LOAD passes here. One the policy did not start replaces what it tracks,
        unless it reloads the same media (seek, lighter picture)."""
        self._returning = False
        if cast is None:
            tracked = self._tracked
            request = self._requests.get(tracked.intent.command_id) if tracked else None
            if request is not None and request.media == media:
                self.last_error = self._notice  # a seek or lighter picture keeps the failure up
                return
            for effect in self._takeover.release(_ROOM, self._tv):
                if effect.kind == DISCARD and effect.cast is not None:
                    self._requests.pop(effect.cast.intent.command_id, None)
        self._forget_failure_locked()  # a different LOAD supersedes the failed one
        self._tracked = cast

    def _confirmed_locked(self, port) -> None:
        if self._tracked is not None:
            self._run_locked(port, self._takeover.confirmed(self._tracked))

    def _outcome_locked(self, port, how: str = "ended", failure: str = "",
                        position: float | None = None, retry: bool = False) -> bool:
        """The current cast is over. ``how`` is the policy event: ``failed``, ``stopped``
        (at the TV) or ``ended`` (finished or lost: a remembered cast is only offered).
        True when another cast took the TV; if that is the remembered one, ``failure``
        and, with ``retry``, Try again at ``position`` are kept for the displaced caster."""
        tracked, self._tracked = self._tracked, None
        if tracked is None:
            return False
        request = self._requests.get(tracked.intent.command_id)
        primed = self._takeover.view(_ROOM, self._tv).primed
        reply = self._run_locked(port, getattr(self._takeover, how)(tracked))
        if reply is None or not reply["accepted"]:
            return False
        returned = self._tracked
        if request is not None and failure and returned is not None and returned.intent == primed:
            self._returning = True
            self._notice = self.last_error = f"{request.caster.name}: {failure}"
            if retry:
                self._retry = _Retry(request.media, request.start if position is None else position,
                                     request.caster, next(self._numbers), self._clock() + PRIMED_TTL)
        return True

    def _forget_failure_locked(self) -> None:
        if self.last_error == self._notice:
            self.last_error = ""
        self._retry, self._notice = None, ""

    def _retry_blocked(self) -> bool:
        return (self.room.snapshot()["playback"]["owner"] not in (None, _CORE)
                or self.external.active())

    def takeover_returned(self) -> bool:
        """The remembered cast was returned after a failure and that failure is still kept."""
        return self._retry is not None

    def takeover_retry_offer(self, *, closing: bool = False) -> dict | None:
        """The displaced caster's Try again, shaped like ``status.cast_recovery``."""
        retry, port = self._retry, self._port
        if (retry is None or port is None or closing or self._closing
                or self._clock() >= retry.until or self._retry_blocked()):
            return None
        return {"token": RETRY + retry.number, "kind": "retry", "label": "Try again",
                "reason": "", "device": getattr(port, "name", "")}

    def takeover_retry(self, number: int) -> str | None:
        """Cast the failed media again as its caster; a refusal message, or None."""
        with self._lock:
            retry = self._retry
            if (retry is None or retry.number != number or self._closing or self._port is None
                    or self._clock() >= retry.until):
                return GONE
            if self._retry_blocked():
                return BUSY
            self._forget_failure_locked()
            reply = self._cast_locked(self._port, retry.media, retry.start, retry.caster)
        return None if reply["accepted"] else "The receiver did not accept this media. Check the TV and try again."

    def takeover_in(self) -> float | None:
        """Seconds until the waiting cast may take the TV (``status.cast_takeover_in``).

        Published beside the card, not in it: the value moves on every publish, and the
        page counts down by itself from it and the snapshot's age."""
        view = self._takeover.view(_ROOM, self._tv)
        return round(view.takeover_in, 1) if view.waiting else None

    def _clear_takeover_locked(self) -> None:
        """Stop, detach, shutdown: nothing waits, is remembered or offered afterwards."""
        self._takeover.stop(_ROOM, self._tv)
        self._requests.clear()
        self._tracked = None
        self._forget_failure_locked()
        self._arm_tick_locked()

    def _arm_tick_locked(self) -> None:
        if self._cancel_tick is not None:
            self._cancel_tick()
            self._cancel_tick = None
        due = self._takeover.next_deadline(_ROOM, self._tv)
        if due is not None and not self._closing:
            self._cancel_tick = self._schedule(max(0.0, due - self._clock()), self.takeover_tick)

    def takeover_tick(self) -> None:
        """Apply the policy's deadlines (stuck, cooldown, expiry) and republish."""
        with self._lock:
            if self._closing or self._port is None:
                return
            self._run_locked(self._port, self._takeover.tick(_ROOM, self._tv))
        if self.on_change is not None:
            self.on_change()

    def takeover_play_now(self, token: object) -> str | None:
        """Someone pressed Play now on the remembered cast; a refusal message, or None."""
        with self._lock:
            primed = self._takeover.view(_ROOM, self._tv).primed
            if self._closing or self._port is None or primed is None or primed.sequence != token:
                return GONE
            if self.room.snapshot()["playback"]["owner"] not in (None, _CORE):
                return BUSY
            self._run_locked(self._port, self._takeover.play_now(_ROOM, self._tv))
        return None

    def takeover_view(self) -> dict | None:
        """``status.cast_takeover``: names only, never a session key or a media path.

        ``waiting`` names who is next and ``failed`` is the displaced caster's message;
        each has its own line on the card. The seconds are ``takeover_in``."""
        view = self._takeover.view(_ROOM, self._tv)
        waiting = self._requests.get(view.waiting.command_id) if view.waiting else None
        primed = self._requests.get(view.primed.command_id) if view.primed else None
        token = PLAY_NOW + view.primed.sequence if view.primed else 0
        notice = self._notice if self.last_error == self._notice else ""
        if waiting is None and primed is None and not notice:
            return None
        return {"waiting": waiting.caster.name if waiting else "", "failed": notice,
                "remembered": {"label": f"{primed.caster.name}: waiting",
                               "token": token} if primed else None}
