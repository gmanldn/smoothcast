"""Bounded, receiver-safe HLS playback stall classification.

Pure state machine: call from the GUI's existing half-second tick with already
cached local progress/receiver status; never probe networks or spawn processes.
An interrupted session, paused film or unverified receiver cannot restart.
"""
from __future__ import annotations

import math
import time

import playback_state
import progress_model


# A receiver reading older than this is unverified, not "stalled". The GUI keeps the
# last good status through missed polls (a busy TV, an 8 s status-helper timeout),
# so its playhead freezes while the TV plays on; judging that frozen number would
# tear down and rebuild a healthy stream (a 13-28 s interruption each time).
STALE_RECEIVER_STATUS_SECONDS = 8.0


class StreamWatchdog:
    """Differentiate encoder and receiver stalls with at most ``max_restarts`` recoveries (default 2, detected after 12 s / 20 s).

    `observe` returns "encoder_stalled", "receiver_stalled" or
    "recovery_exhausted" for a confirmed owned, playing HLS stream. Any
    returned stall name grants exactly one restart; later stalls are reported
    without restarting. Ended, paused, busy and foreign streams are ignored.
    """

    def __init__(
        self, *, encoder_timeout: float = 12.0,
        receiver_timeout: float = 20.0, max_restarts: int = 2,
    ) -> None:
        self.encoder_timeout = encoder_timeout
        self.receiver_timeout = receiver_timeout
        self.max_restarts = max_restarts
        self.suspect_after = 6.0  # show "slow" long before the restart timeouts
        # One HLS segment (2 s) or less leaves no practical cushion for a
        # receiver stall. In that measured case, surface and recover sooner.
        self.thin_buffer_seconds = 2.0
        self.reset()

    def reset(self) -> None:
        self._session = None
        self._epoch = None
        self._encoder_value: float | None = None
        self._encoder_advanced_at: float | None = None
        self._receiver_value: float | None = None
        self._receiver_advanced_at: float | None = None
        self.restarts = 0
        self._exhausted_reported = False
        self._eligible = False
        self._seen_at: float | None = None
        self._restart_at: float | None = None
        self._restart_kind = ""
        self._active_suspect_after = self.suspect_after
        self._ahead: float | None = None
        self._ahead_at: float | None = None

    @staticmethod
    def _seconds(value: object) -> float | None:
        if type(value) not in (int, float):
            return None
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None

    @staticmethod
    def _finite(value: object) -> float | None:
        if type(value) not in (int, float):
            return None
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None

    def observe(
        self, *, session: object | None, epoch: object, now: float,
        receiver_state: str, owned: bool, busy: bool,
        encoder_seconds: object, receiver_seconds: object,
        encoder_done: bool = False, seconds_remaining: float | None = None,
        buffer_ahead_seconds: object = None, receiver_age: object = None,
    ) -> str | None:
        if session is None:
            self.reset()
            return None
        if session is not self._session:
            self.reset()
            self._session = session
        if epoch != self._epoch:
            self._epoch = epoch
            # FFmpeg restarts at zero, but total recovery allowance belongs
            # to the original session and survives a seek/restart generation.
            self._encoder_value = self._receiver_value = None
            self._encoder_advanced_at = self._receiver_advanced_at = now

        encoded = self._seconds(encoder_seconds)
        received = self._seconds(receiver_seconds)
        if encoded is not None and (
            self._encoder_value is None or encoded > self._encoder_value + 0.25
        ):
            self._encoder_advanced_at = now
            self._encoder_value = encoded
        if received is not None and (
            self._receiver_value is None or received > self._receiver_value + 0.25
        ):
            self._receiver_advanced_at = now
            self._receiver_value = received

        # The TV's actual media URL is the ownership authority. Never
        # restart playback merely because something is visible on the port.
        age = self._seconds(receiver_age)
        if (not owned or busy or receiver_state not in {"PLAYING", "BUFFERING"}
                or (age is not None and age > STALE_RECEIVER_STATUS_SECONDS)
                or encoder_done or
                (seconds_remaining is not None and seconds_remaining <= 8)):
            # Resume from pause/network loss without counting those seconds
            # as lost frames. Keep the session-level retry budget.
            self._encoder_advanced_at = self._receiver_advanced_at = now
            self._eligible = False
            self._seen_at = now
            return None
        self._eligible = True
        self._seen_at = now

        ahead = self._finite(buffer_ahead_seconds)
        self._ahead, self._ahead_at = ahead, now if ahead is not None else None
        thin_buffer = ahead is not None and ahead <= self.thin_buffer_seconds
        encoder_timeout = self.encoder_timeout * (0.5 if thin_buffer else 1.0)
        receiver_timeout = self.receiver_timeout * (0.5 if thin_buffer else 1.0)
        suspect_after = self.suspect_after * (0.5 if thin_buffer else 1.0)
        self._active_suspect_after = suspect_after

        encoder_stalled = (
            self._encoder_value is not None and
            self._encoder_advanced_at is not None and
            now - self._encoder_advanced_at >= encoder_timeout
        )
        receiver_stalled = (
            self._receiver_value is not None and
            self._receiver_advanced_at is not None and
            self._encoder_value is not None and
            self._encoder_advanced_at is not None and
            now - self._encoder_advanced_at < encoder_timeout / 2 and
            now - self._receiver_advanced_at >= receiver_timeout and
            not encoder_stalled
        )
        if not (encoder_stalled or receiver_stalled):
            return None
        if self.restarts >= self.max_restarts:
            if self._exhausted_reported:
                return None
            self._exhausted_reported = True
            return "recovery_exhausted"
        self.restarts += 1
        self._encoder_advanced_at = self._receiver_advanced_at = now
        self._restart_at = now
        self._restart_kind = "encoder" if encoder_stalled else "receiver"
        return "encoder_stalled" if encoder_stalled else "receiver_stalled"

    def fresh_buffer_ahead(self, now: float, max_age: float = 10.0) -> float | None:
        """Last measured encoder-ahead seconds of an owned, playing stream, or None when
        unmeasured, negative or older than ``max_age`` (monotonic ``now``). Never inferred."""
        ahead, at = self._ahead, self._ahead_at
        if ahead is None or at is None or ahead < 0 or not 0 <= now - at <= max_age:
            return None
        return ahead

    def status(self) -> dict:
        """What the user should see right now; pure read of the last ``observe``.

        stage: idle | ok | suspect | recovering | exhausted. ``stalled_for`` is
        seconds without progress on the side that is stuck (None when ok).
        """
        now = self._seen_at
        base = {"stage": "idle", "stalled_for": None, "side": "", "restarts": self.restarts,
                "max_restarts": self.max_restarts}
        if now is None or self._session is None:
            return base
        if self._exhausted_reported:
            return {**base, "stage": "exhausted", "side": self._restart_kind}
        if not self._eligible:
            return {**base, "stage": "ok"}
        enc = now - self._encoder_advanced_at if self._encoder_advanced_at is not None else 0.0
        rcv = now - self._receiver_advanced_at if self._receiver_advanced_at is not None else 0.0
        if self._restart_at is not None and now - self._restart_at < 20.0 and max(enc, rcv) < self._active_suspect_after:
            return {**base, "stage": "recovering", "side": self._restart_kind,
                    "stalled_for": round(now - self._restart_at, 1)}
        worst, side = (enc, "encoder") if enc >= rcv else (rcv, "receiver")
        if worst >= self._active_suspect_after:
            return {**base, "stage": "suspect", "side": side, "stalled_for": round(worst, 1)}
        return {**base, "stage": "ok"}


_LEVEL_CLASS = {"warn": "warning", "info": "accent", "error": "error"}


def _log_activity(window, view: dict) -> None:
    """Mirror recovery changes into the native Activity console (best effort)."""
    note = getattr(window, "_console", None)
    if note is None:
        return
    import activity_feed
    feed = getattr(window, "_activity_feed", None)
    if feed is None:
        feed = window._activity_feed = activity_feed.ActivityFeed()
    cursor = getattr(window, "_activity_seq", 0)
    feed.observe({"recovery": {"stage": view.get("stage"), "title": view.get("title"),
                               "detail": view.get("detail")}})
    for line in feed.snapshot(cursor):
        window._activity_seq = line["seq"]
        note(line["text"])


def show_recovery(window) -> None:
    """Mirror ``StreamWatchdog.status`` into the native banner (duck-typed, cheap, idempotent)."""
    label = getattr(window, "recovery_banner", None)
    if label is None:
        return
    import recovery_view  # local: keeps this module importable without the view
    v = recovery_view.view(window._stream_watchdog.status())
    key = (v["show"], v["level"], v["title"], v["detail"])
    if getattr(window, "_recovery_key", None) == key:
        return  # no redundant redraw
    window._recovery_key = key
    _log_activity(window, v)
    for css in _LEVEL_CLASS.values():
        label.remove_css_class(css)
    if v["show"]:
        label.add_css_class(_LEVEL_CLASS.get(v["level"], "accent"))
        label.set_text(f"{v['title']} — {v['detail']}")
    label.set_visible(bool(v["show"]))


def _evidence(outcome: str, encoder_s, receiver_s, buffer_ahead, receiver_age, state) -> str:
    """One line of the numbers behind a restart so causes are read, not inferred (#769)."""
    def num(value) -> str:
        return f"{value:.1f}s" if type(value) in (int, float) and math.isfinite(value) else "n/a"
    return (f"cause={outcome} receiver_state={state or 'n/a'} encoder_out={num(encoder_s)} "
            f"receiver_pos={num(receiver_s)} buffer_ahead={num(buffer_ahead)} "
            f"receiver_age={num(receiver_age)}")


def recover_window(window, snapshot: progress_model.Progress, position: float | None) -> None:
    """Apply pure health verdicts to the current GTK window without blocking."""
    session = window.session
    state = session.state if session is not None else None
    if (session is None or session.mode != "transcode" or state is None):
        window._stream_watchdog.reset()
        show_recovery(window)
        return
    info = window.device_info
    owned = playback_state.hls_session_matches(
        info, state.stream_url, state.title,
    )
    remaining = (
        max(0.0, state.duration - position)
        if state.duration and position is not None else None
    )
    encoded_position = playback_state.absolute_encoded_position(
        state.offset, snapshot.out_time, state.duration,
        speed=getattr(state, "speed", 1.0),
    )
    buffer_ahead = (
        encoded_position - position
        if encoded_position is not None and position is not None else None
    )
    seen_at = getattr(window, "_receiver_seen_at", None)
    receiver_age = (time.monotonic() - seen_at
                    if type(seen_at) in (int, float) else None)
    outcome = window._stream_watchdog.observe(
        session=session, epoch=state.started_at, now=time.monotonic(),
        receiver_state=window.device_state,
        owned=owned, busy=window.busy or window._closing or window._cast_starting,
        encoder_seconds=snapshot.out_time,
        receiver_seconds=info.get("current_time") if info else None,
        encoder_done=snapshot.done,
        seconds_remaining=remaining,
        buffer_ahead_seconds=buffer_ahead, receiver_age=receiver_age,
    )
    show_recovery(window)
    if outcome in {"encoder_stalled", "receiver_stalled"}:
        # Restart is local/async and only permitted while the receiver
        # reports our *exact* HLS URL. Never hijack unrelated TV content.
        window.busy = True
        window._refresh_controls()
        reason = ("FFmpeg stopped advancing" if outcome == "encoder_stalled"
                  else "the receiver stopped consuming HLS media")
        window.toast("Playback stalled; attempting one safe restart", error=True)
        evidence = _evidence(outcome, snapshot.out_time, info.get("current_time") if info else None,
                             buffer_ahead, receiver_age, window.device_state)
        window._console(f"Watchdog: {reason}; restarting owned HLS stream once ({evidence})")
        target = max(0.0, position if position is not None else state.offset)
        window._restart_at(session, target)
    elif outcome == "recovery_exhausted":
        window.toast("Playback remains stalled — automatic retries exhausted", error=True)
        window._console("Watchdog: one restart already attempted; manual diagnosis required")


