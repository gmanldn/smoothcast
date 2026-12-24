"""Headless owner half of the stuck-cast takeover (#8818 slice 2). GTK-free.

``HeadlessOwner`` mixin around ``cast_takeover.TakeoverPolicy``. A portal cast names
its caster; the same caster recasting, or a cast nobody is named for, loads at once
as before. A different caster waits as next up until the current cast is stuck or
confirmed (and the TV's cooldown is over). A stuck cast is *remembered*, not kept
preparing: it is prepared again from scratch, and only when someone presses Play now.
It never returns by itself, so the failed caster's "Try again" offer stays theirs.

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

from cast_intent import CAST_NOW, Intent
from cast_takeover import DISCARD, START, Cast, TakeoverPolicy

_ROOM = "room"
_CORE = "core"
# Play now travels as a "recover" action: its tokens start above any recovery counter.
PLAY_NOW = 2**30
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

    def _init_takeover(self, clock: Callable[[], float], schedule) -> None:
        self._clock = clock
        self._schedule = schedule or timer
        self._takeover = TakeoverPolicy(clock=clock)
        self._requests: dict[str, _Request] = {}
        self._tracked: Cast | None = None  # the policy's cast behind the current LOAD
        self._tv = ""
        self._numbers = count(1)
        self._cancel_tick: Callable[[], None] | None = None

    def _cast_locked(self, port, media: str, start: float, caster: Caster) -> dict:
        state = self.room.snapshot()["playback"]
        if state["owner"] not in (None, _CORE):
            return self._play(port, media, start=start)  # refused as before: not ours
        target = getattr(port, "name", "") or "tv"
        if target != self._tv:
            self._clear_takeover_locked()
            self._tv = target
        self._run_locked(port, self._takeover.tick(_ROOM, target))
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
        if cast is None:
            tracked = self._tracked
            request = self._requests.get(tracked.intent.command_id) if tracked else None
            if request is not None and request.media == media:
                return
            for effect in self._takeover.release(_ROOM, self._tv):
                if effect.kind == DISCARD and effect.cast is not None:
                    self._requests.pop(effect.cast.intent.command_id, None)
        self._tracked = cast

    def _confirmed_locked(self, port) -> None:
        if self._tracked is not None:
            self._run_locked(port, self._takeover.confirmed(self._tracked))

    def _outcome_locked(self, port) -> bool:
        """The current cast failed, finished or was lost. True when a waiting cast took
        the TV; a remembered one is only ever offered (``ended``, never ``failed``)."""
        tracked, self._tracked = self._tracked, None
        return tracked is not None and self._run_locked(port, self._takeover.ended(tracked)) is not None

    def _clear_takeover_locked(self) -> None:
        """Stop, detach, shutdown: nothing waits or is remembered afterwards."""
        self._takeover.stop(_ROOM, self._tv)
        self._requests.clear()
        self._tracked = None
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
        """``status.cast_takeover``: names only, never a session key or a media path."""
        view = self._takeover.view(_ROOM, self._tv)
        waiting = self._requests.get(view.waiting.command_id) if view.waiting else None
        primed = self._requests.get(view.primed.command_id) if view.primed else None
        token = PLAY_NOW + view.primed.sequence if view.primed else 0
        if waiting is None and primed is None:
            return None
        return {"waiting": f"{waiting.caster.name}: waiting" if waiting else "",
                "remembered": {"label": f"{primed.caster.name}: waiting",
                               "token": token} if primed else None}
