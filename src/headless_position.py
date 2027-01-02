"""Translate receiver time into source seconds for headless HLS recovery."""
from __future__ import annotations

import math
import threading
import time

import playback_state


STARVE_LEAD = 6.0  # encoded seconds ahead of playback below which the receiver is running dry
LENGTH_SLACK = 3.0  # receiver and catalogue lengths of one video differ by less than this
MIDROLL_FLOOR = 480.0  # YouTube puts adverts inside videos of eight minutes or more only


def _valid_source_seconds(value: object) -> float | None:
    """Source coordinates must be finite, nonnegative, and genuinely numeric."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


class StreamClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.clear()

    def start(self, offset: float, duration: float, speed: float = 1.0, *, confirmed: bool = True,
              origin: float | None = None) -> None:
        """The encoder began at source second ``offset``. The TV's zero is there too, unless
        it was given the film's full length: then ``origin`` is the film's start (#10670)."""
        offset = max(0.0, offset) if math.isfinite(offset) else 0.0
        with self._lock:
            self._offset = self._position = offset
            self._origin = offset if origin is None else origin
            self._duration = duration if math.isfinite(duration) and duration > 0 else None
            self._speed = speed if math.isfinite(speed) and speed > 0 else 1.0
            self._display_base, self._display_at = offset, time.monotonic()
            self._display_state, self._sample = ("PLAYING" if confirmed else "BUFFERING"), None
            self._capture: tuple[object, float | None, str] | None = None
            self._confirmed_state = self._display_state  # newest report or acknowledged command
            self._provider, self._known, self._doubtful = False, None, False

    def clear(self) -> None:
        with self._lock:
            self._offset, self._origin, self._speed = 0.0, 0.0, 1.0
            self._position = self._duration = None
            self._display_base, self._display_at = None, time.monotonic()
            self._display_state, self._sample = "IDLE", None
            self._capture = None
            self._confirmed_state = "IDLE"
            self._provider, self._known, self._doubtful = False, None, False

    def native_player(self) -> None:
        """This stream plays in the receiver's own app (YouTube), whose status also
        reports its adverts, so the length is revised from later samples."""
        with self._lock:
            self._provider = True

    def note_length(self, seconds: float) -> None:
        """The video's own catalogue length: it outranks whatever a native player reports."""
        with self._lock:
            if self._provider and math.isfinite(seconds) and seconds > 0:
                self._known = seconds
                self._relength(seconds)

    def _relength(self, seconds: float) -> None:
        previous, self._duration = self._duration, seconds
        self._doubtful = False
        if (previous is None or self._position is None or abs(seconds - previous) <= LENGTH_SLACK
                or self._position > previous + LENGTH_SLACK):
            return
        # The place held so far was inside an advert, not the video.
        self._position = self._display_base = self._offset
        self._display_at = time.monotonic()
        self._sample = None

    def _advert(self, reported: object, seconds: float | None) -> bool:
        """Follow a native player's length; True for an advert sample, which must not
        replace the video's length or place."""
        if (not self._provider or isinstance(reported, bool)
                or not isinstance(reported, (int, float)) or not 0 < reported <= 1e9):
            return False  # a missing length never erases a known one
        if seconds is not None and seconds > reported + LENGTH_SLACK:
            # Playback is past it: a length left over from an advert.
            if self._known is None and self._duration is not None and seconds > self._duration + LENGTH_SLACK:
                self._duration = None
            return False
        expected = self._known or self._duration
        if self._known is None and expected is not None:
            # A shorter length under MIDROLL_FLOOR cannot be a mid-roll, so the
            # longer one was an advert or this one is: publish neither, keep following.
            self._doubtful = expected < MIDROLL_FLOOR and reported < expected - LENGTH_SLACK
            if self._doubtful:
                return False
        if expected is not None and (reported < expected - LENGTH_SLACK
                                     or (self._known is not None and reported > expected + LENGTH_SLACK)):
            return True
        if self._known is None:
            self._relength(float(reported))  # without a catalogue length, the longest wins
        return False

    def observe(self, info: dict | None, active: bool) -> None:
        """Keep the latest confirmed position when playback goes idle or offline."""
        current = (info or {}).get("current_time")
        state = str((info or {}).get("player_state") or "").upper()
        with self._lock:
            if self._position is None:
                return
            if not active:
                self._set_display_state("BUFFERING")
                return
            if state not in {"PLAYING", "PAUSED", "BUFFERING"}:
                state = self._display_state  # older ports may omit player_state
            try:  # an integer beyond float range is junk, not a position
                seconds = None if isinstance(current, bool) else float(current) if isinstance(current, (int, float)) else None
            except OverflowError:
                seconds = None
            if seconds is not None and (not math.isfinite(seconds) or seconds < 0):
                seconds = None
            if self._advert((info or {}).get("duration"), seconds):
                self._set_display_state("BUFFERING")  # the video is not advancing
                return
            stamp = (info or {}).get("status_stamp")
            if stamp is not None:
                # A cached status delivered again (a volume change republishes it)
                # says nothing new, so it cannot undo a later acknowledged command.
                # It may still end the BUFFERING shown while status was missing.
                capture = (stamp, seconds, state)
                if capture == self._capture:
                    self._set_display_state(self._confirmed_state)
                    return
                self._capture = capture
            self._confirmed_state = state
            if seconds is None:
                self._set_display_state(state)
                return
            position = playback_state.absolute_encoded_position(
                self._origin, seconds, self._duration or 0.0, speed=self._speed)
            if position is not None:
                # A buffering receiver can briefly reset its transport clock.
                # A backward sample must not rewind either anchor until a
                # confirmed PLAYING/PAUSED sample or acknowledged seek agrees.
                if (state == "BUFFERING" and position < self._position
                        and self._display_base is not None
                        and position < self._display_base):
                    self._set_display_state("BUFFERING")
                    return
                self._position = position
                sample = (position, state)
                # A new stamped capture is evidence even when the receiver's
                # clock has not advanced. Only cached/legacy repeats may project.
                if stamp is not None or sample != self._sample:
                    self._sample = sample
                    self._display_base, self._display_at = position, time.monotonic()
                    self._display_state = state

    def _project(self, now: float) -> float | None:
        value = self._display_base
        if value is None:
            return None
        if self._display_state == "PLAYING":
            value += max(0.0, now - self._display_at) * self._speed
        return min(value, self._duration) if self._duration is not None else value

    def _set_display_state(self, state: str) -> None:
        if state != self._display_state:
            now = time.monotonic()
            self._display_base, self._display_at = self._project(now), now
            self._display_state = state
            self._sample = None

    def transport(self, state: str, position: float | None = None) -> None:
        """Update the display anchor after an acknowledged transport command."""
        with self._lock:
            if self._display_base is None:
                return
            self._set_display_state(state)
            if state in ("PLAYING", "PAUSED"):  # a seek may pass BUFFERING through
                self._confirmed_state = state
            position = _valid_source_seconds(position)
            if position is not None:
                # A native player's unconfirmed length may be an advert's: never clamp to it.
                limit = self._known if self._provider else self._duration
                if limit is not None:
                    position = min(position, limit)
                # An acknowledged seek is the new confirmed place: a stale
                # sample must not rewind to, nor a recovery resume, the old one.
                self._position = self._display_base = position
                self._display_at = time.monotonic()
                self._sample = None

    def display(self) -> tuple[float | None, float, str]:
        """Projected source position, speed and state; no receiver I/O."""
        with self._lock:
            return self._project(time.monotonic()), self._speed, self._display_state

    def starving(self, encoded: object) -> bool:
        """Is the receiver short of media (#5549)? It has not played past the start, it is
        buffering, or under ``STARVE_LEAD`` of the ``encoded`` stream seconds remain ahead.
        A Cast TV reports only changes, so its last report can be from the film's first
        second: judge the projected place, which stands still until it says PLAYING."""
        with self._lock:
            if (self._position is None or isinstance(encoded, bool)
                    or not isinstance(encoded, (int, float))):
                return True
            try:
                encoded = float(encoded)
            except OverflowError:
                return True
            if not math.isfinite(encoded) or encoded < 0:
                return True
            position = self._project(time.monotonic())
            played = (position - self._offset) / self._speed
            return (position <= self._offset + 1 or self._display_state == "BUFFERING"
                    or encoded - played < STARVE_LEAD)

    def buffer_ahead(self, encoded: object) -> float | None:
        """Source seconds the ``encoded`` stream seconds lead the projected playhead,
        or None unless it is playing or buffering (#10113)."""
        with self._lock:
            end = _valid_source_seconds(encoded)
            position = self._project(time.monotonic())
            if end is None or position is None or self._display_state not in ("PLAYING", "BUFFERING"):
                return None
            ahead = self._offset + end * self._speed - position
            # A measured exhausted buffer is zero, not missing telemetry.
            return max(0.0, ahead) if math.isfinite(ahead) else None

    def value(self) -> float | None:
        with self._lock:
            return self._position

    def duration(self) -> float | None:
        with self._lock:
            return None if self._doubtful else self._duration

    def stream_time(self, source: float) -> float | None:
        """Receiver seconds for source second ``source``, if the HLS stream contains it."""
        source = _valid_source_seconds(source)
        if source is None:
            return None
        with self._lock:
            elapsed = (source - self._origin) / self._speed
        return elapsed if math.isfinite(elapsed) and elapsed >= 0 else None

    def reported(self, info: dict | None) -> float | None:
        """The source second in one TV report as it stands, before any smoothing."""
        seconds = _valid_source_seconds((info or {}).get("current_time"))
        with self._lock:
            return None if seconds is None else playback_state.absolute_encoded_position(
                self._origin, seconds, self._duration or 0.0, speed=self._speed)

    def encoder_time(self, source: float) -> float | None:
        """Seconds into the encoder's own output for ``source``; None before its start."""
        source = _valid_source_seconds(source)
        if source is None:
            return None
        with self._lock:
            elapsed = (source - self._offset) / self._speed
        return elapsed if math.isfinite(elapsed) and elapsed >= 0 else None
