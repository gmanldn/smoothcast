"""A-B repeat for ``HeadlessOwner`` (#9611). GTK-free.

One loop, bound to the item and receiver port it was marked on. It is read, marked
and followed only while that is still our own playback: never on another sender's
cast. Our own restarts of the same item (a seek past the HLS window, an audio
edit) keep it; Stop, another item or a lost receiver drop it. Receiver status
arrives only on changes, so the boundary is watched with a short timer on the
port's projected clock; the status feed and ``cast_session`` are untouched.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import ab_repeat
import error_log

_CORE = "core"
POLL = 0.5  # longest wait between looks at the playhead
END_SLACK = 1.0  # a B this close to the length is the end of the item
MIN_REPLAY = 2.0  # shortest loop worth a fresh LOAD
REFUSED = "A–B repeat stopped: the TV or speaker would not go back to A."


class ABRepeatMixin:
    """Needs the owner's ``_lock``, ``_port``, ``_closing``, ``_load_idle``, ``_schedule``,
    ``_play``, ``room``, ``external``, ``playback_display`` and ``playback_duration``."""

    if TYPE_CHECKING:
        _lock: Any
        _port: Any
        _closing: bool
        _load_idle: Any
        _schedule: Callable
        _play: Callable[..., dict]
        room: Any
        external: Any
        last_error: str
        on_change: Callable[[], object] | None
        playback_display: Callable[[str], Any]
        playback_duration: Callable[[str], float]

    def _init_ab_repeat(self) -> None:
        self._ab = ab_repeat.ABRepeat()
        self._ab_target: tuple[object, str] | None = None  # (port, item) it was marked on
        self._ab_cancel: Callable[[], None] | None = None

    def _ab_clear(self) -> None:
        self._ab_disarm()
        self._ab.clear()
        self._ab_target = None

    def _ab_disarm(self) -> None:
        if self._ab_cancel is not None:
            self._ab_cancel()
            self._ab_cancel = None

    def _ab_arm(self, delay: float = POLL) -> None:
        self._ab_disarm()
        if self._ab.end is not None and not self._closing:
            self._ab_cancel = self._schedule(delay, self.ab_repeat_tick)

    def _ab_live(self, port, item: str) -> bool:
        """The loop belongs to ``item`` on ``port`` and that is still our own playback."""
        state = self.room.snapshot()["playback"]
        return (self._ab_target == (port, item) and port is self._port and state["item"] == item
                and state["owner"] == _CORE and state["status"] != "idle" and self._ab_ours(port))

    def _ab_ours(self, port) -> bool:
        return not (self.external.active(getattr(port, "name", "") or "")
                    or getattr(port, "taken_over", lambda: False)())

    def _ab_on_play(self, port, media: str) -> None:
        """Before a LOAD claims the room: anything but a restart of the looped item clears."""
        if not self._ab_live(port, media):
            self._ab_clear()

    def ab_repeat_view(self) -> dict:
        """``status.ab_repeat``: always a document, empty when no loop applies."""
        import ab_repeat_marks  # deferred: engine imports stay out of a receiver-less daemon
        target = self._ab_target
        live = target is not None and self._ab_live(*target)
        return ab_repeat_marks.view(self._ab if live else ab_repeat.ABRepeat())

    def _ab_command(self, port, op: str) -> dict:
        """mark_a / mark_b / clear on our current item. Called under the owner lock."""
        import ab_repeat_marks
        state = self.room.snapshot()["playback"]
        item = state["item"]
        if state["owner"] != _CORE or state["status"] == "idle" or not self._ab_ours(port):
            return {"accepted": False, "reason": "not_playing", "command": "ab_repeat"}
        if not self._ab_live(port, item):
            self._ab_clear()
        if op == "clear":
            self._ab_clear()
            return {"accepted": True, "command": "ab_repeat", "message": "A–B repeat cleared"}
        duration = self.playback_duration(item)
        display = self.playback_display(item)
        if not duration > 0 or display is None or display[2] not in ("PLAYING", "PAUSED"):
            return {"accepted": False, "reason": "not_seekable", "command": "ab_repeat"}
        outcome = ab_repeat_marks.apply(self._ab, op, display[0], duration)
        if not outcome.ok:
            return {"accepted": False, "reason": "bad_mark", "command": "ab_repeat",
                    "message": outcome.message}
        self._ab_target = (port, item)
        self._ab_arm()
        return {"accepted": True, "command": "ab_repeat", "message": outcome.message}

    def ab_repeat_tick(self) -> None:
        """Seek back to A once the playhead reaches B. Checked and sent under one lock."""
        changed = False
        with self._lock:
            self._ab_cancel = None
            target = self._ab_target
            if self._closing or target is None:
                return
            port, item = target
            if not self._ab_live(port, item):
                self._ab_clear()
                return
            delay = POLL
            wait_loaded = getattr(port, "wait_loaded", None)
            if self._load_idle.is_set() and (wait_loaded is None or wait_loaded(0)):
                display = self.playback_display(item)
                end = self._ab.end
                # Only a confirmed PLAYING: never while paused, buffering or in an advert.
                if display is not None and display[2] == "PLAYING" and display[0] is not None and end:
                    position, rate = display[0], display[1]
                    if position < end:
                        self._ab.manual_seek(position)  # away from A: the next B counts again
                        delay = min(POLL, max(0.05, (end - position) / (rate or 1.0)))
                    start = self._ab.boundary_target(position, playing=True)
                    if start is not None:
                        self._ab_go_back(port, item, start)
                        changed = True
            self._ab_arm(delay)
        if changed and self.on_change is not None:
            self.on_change()

    def _ab_go_back(self, port, item: str, start: float) -> None:
        """The seek command's own route: restart the stream where A left the HLS window."""
        try:
            reload_at_seek = getattr(port, "reload_at_seek", None)
            if reload_at_seek is not None and reload_at_seek(start):
                ok = self._play(port, item, start=start)["accepted"]
            else:
                ok = port.seek(start)
        except Exception:  # noqa: BLE001 - a failed seek ends the loop, never the timer thread silently
            error_log.log("A-B repeat seek failed", exc_info=True, code="cast.backend_failure")
            ok = False
        if not ok:
            self._ab_clear()
            self.last_error = REFUSED

    def _ab_replay_finished(self, port, item: str, stopped_at_receiver: bool) -> bool:
        """B at the end: the item finished first, so start it again at A. Any other finish,
        including a Stop on the TV, drops the loop and sends nothing."""
        start, end = self._ab.start, self._ab.end
        replay = (not stopped_at_receiver and start is not None and end is not None
                  and self._ab_live(port, item)
                  and end >= self.playback_duration(item) - END_SLACK
                  and end - start >= MIN_REPLAY)  # a receiver ending at once must not LOAD-loop
        if not replay:
            self._ab_clear()
            return False
        return bool(self._play(port, item, start=start)["accepted"])
