"""One GTK-free update-button state source shared by desktop and web (#3021, #3003).

Two pure pieces, no I/O, no clock of their own (callers pass ``now``):

* ``button_state(snapshot)`` maps an update runner ``snapshot()`` to exactly one of
  ``STATES``. Missing optional keys degrade to the older coarse meaning.
* ``AutoPolicy`` decides *when* the app may act on its own: a no-restart update applies
  30 s after it turns ready, a restart-needed update notifies (rate limited) and restarts
  itself once after 24 h of idle playback. Nothing is ever applied or restarted during
  playback, and a user click always wins and cancels the pending automatic action.
"""
from __future__ import annotations

from dataclasses import dataclass

STATES = ("current", "checking", "available", "downloading", "ready", "applying",
          "restart_needed", "failed")
AUTO_APPLY_S = 30.0
IDLE_RESTART_S = 24 * 3600.0
REMIND_EVERY_S = 6 * 3600.0
_REASON_LIMIT = 160


@dataclass(frozen=True)
class ButtonView:
    state: str
    orange: bool
    restarts: bool          # applying this update bounces the app (unknown counts as yes)
    token: str              # identity of the candidate; a change cancels pending timers
    reason: str = ""        # one concise failure reason, only for ``failed``
    can_retry: bool = False


def _text(value: object) -> str:
    return " ".join(value.split())[:_REASON_LIMIT] if isinstance(value, str) else ""


def button_state(snapshot: object) -> ButtonView:
    snap = snapshot if isinstance(snapshot, dict) else {}
    raw = snap.get("state")
    restarts = snap.get("restart_scope") != "none"  # advisory; only an explicit "none" is safe
    token = _text(snap.get("tip") or snap.get("target_version") or snap.get("candidate_label"))
    if raw in ("checking",):
        state = "checking"
    elif raw == "updating":
        state = "applying"
    elif raw == "restarting":
        state = "restart_needed" if snap.get("restart_pending") else "applying"
    elif raw in ("failed", "blocked"):
        return ButtonView("failed", False, restarts, token,
                          _text(snap.get("message")) or "The update did not finish.", True)
    elif raw == "waiting" or snap.get("downloading"):
        state = "downloading"
    elif raw == "available":
        if snap.get("downloaded") is False:
            state = "available"
        elif restarts:
            state = "restart_needed"
        else:
            state = "ready"
    else:  # idle, current, anything unknown
        state = "current"
    return ButtonView(state, state in ("ready", "restart_needed"), restarts, token)


class AutoPolicy:
    """Decides the next automatic action. ``step`` returns one of
    ``None | "apply" | "notify" | "restart"``; the caller performs it."""

    def __init__(self) -> None:
        self._token: str | None = None
        self._state: str | None = None
        self._ready_at = 0.0
        self._idle_since: float | None = None
        self._last_notified: float | None = None
        self._cancelled = False
        self._restarted: set[str] = set()

    def user_clicked(self) -> None:
        """A click wins: drop any pending automatic action for this candidate."""
        self._cancelled = True

    def step(self, view: ButtonView, playing: bool, now: float) -> str | None:
        if (view.token, view.state) != (self._token, self._state):
            self._token, self._state, self._ready_at = view.token, view.state, now
            self._cancelled, self._last_notified = False, None
            self._idle_since = None
        if playing:
            self._idle_since = None
            return None
        if self._idle_since is None:
            self._idle_since = now
        if self._cancelled:
            return None
        if view.state == "ready" and not view.restarts:
            return "apply" if now - self._ready_at >= AUTO_APPLY_S else None
        if view.state == "restart_needed":
            if view.token in self._restarted:
                return None
            if now - max(self._ready_at, self._idle_since) >= IDLE_RESTART_S:
                self._restarted.add(view.token)
                return "restart"
            if self._last_notified is None or now - self._last_notified >= REMIND_EVERY_S:
                self._last_notified = now
                return "notify"
        return None
