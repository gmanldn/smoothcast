"""Watch a headless transcode's encode pace and remember its step-down (#5549).

``PaceWatch`` belongs to one ``CastReceiverPort``. It samples the current session's
encoder progress on a runtime-owned daemon (cached snapshots: no disk or receiver
I/O), reports a slower-than-playback encode to ``on_slow`` (the owner, which decides
whether a restart is safe) and remembers which items already use the lighter picture,
so one item is stepped down once and never restarted in a loop.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import encode_pace
import error_log
import task_runtime

POLL = 1.0  # seconds between progress samples
MAX_SAMPLE_AGE = 3 * POLL  # a delayed worker must not act on an old verdict
LIGHTER_QUALITY = "saver"  # the existing 720p software tier a slow encode steps down to
MEMORY = 64  # stepped-down items remembered by one port


class PaceWatch:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._last_sample_at: float | None = None
        self._current: tuple[Any, str, encode_pace.Pace, bool, Any] | None = None
        self._lighter: dict[str, None] = {}
        self.on_slow: Callable[[str], None] | None = None

    def quality(self, media: str, configured: str) -> str:
        with self._lock:
            return LIGHTER_QUALITY if media in self._lighter else configured

    def start(self, session, media: str, info, quality: str) -> None:
        """Watch ``session`` until ``stop``. Only a local file's video transcode is judged:
        a source still arriving, or a browser stream, is paced by its input, not this computer."""
        self.stop()
        if (not callable(getattr(session, "progress", None))
                or getattr(session, "mode", "") != "transcode"
                or getattr(info, "is_audio_only", False) is True
                or getattr(info, "browser_source", None) is not None
                or getattr(session, "_growing_input_path", None) is not None):
            return
        # The lighter tier only shrinks a *software* encode; never restart for nothing.
        can_step = (getattr(session, "used_software_fallback", False) is True
                    and quality != LIGHTER_QUALITY)
        runtime = task_runtime.shared()
        scope = runtime.scope()
        with self._lock:
            self._current = (session, media, encode_pace.Pace(), can_step, scope)
            self._last_sample_at = None

        def pump(_scope) -> None:
            while not scope.wait(POLL) and self.sample(session, time.monotonic()):
                pass

        if runtime.spawn_daemon("encode-pace", scope, pump,
                                thread_name="smoothcast-encode-pace") is None:
            scope.cancel()

    def stop(self, session=None) -> None:
        """End the watch (of ``session`` only, when given)."""
        with self._lock:
            current = self._current
            if current is None or (session is not None and current[0] is not session):
                return
            self._current = None
            self._last_sample_at = None
        current[4].cancel()

    def sample(self, session, now: float) -> bool:
        """One progress sample of ``session``; False once it is no longer watched."""
        with self._lock:
            current = self._current
            if current is None or current[0] is not session:
                return False
        captured_at = self._clock()
        try:
            progress = session.progress()
        except Exception:  # noqa: BLE001 - one missing sample must not end monitoring
            with self._lock:
                if self._current is not current:
                    return False
                current[2].reset()  # unknown interval is not evidence of a slow encoder
                self._last_sample_at = None
            error_log.log_throttled("encode-pace-sample", "Encoder progress temporarily unavailable",
                                    code="cast.backend_failure")
            return True
        with self._lock:
            if self._current is not current:
                return False
            _session, media, pace, can_step, _scope = current
            pace.observe(now, getattr(progress, "out_time", None),
                         getattr(progress, "done", False) is True)
            self._last_sample_at = captured_at
            ask = can_step and self._fresh() and not _scope.cancelled and pace.slow() and media not in self._lighter
        notify = self.on_slow
        if ask and notify is not None:
            notify(media)  # every sample while slow: the owner decides when it is safe
        return True

    def _fresh(self) -> bool:
        """Under the lock: age the observation from before the progress read."""
        return (self._last_sample_at is not None
                and 0 <= self._clock() - self._last_sample_at <= MAX_SAMPLE_AGE)

    def view(self, session, media: str) -> dict | None:
        """``encode_pace.label``'s input for ``session`` playing ``media``, or None."""
        with self._lock:
            current = self._current
            lighter = media in self._lighter
            if current is None or current[0] is not session or current[1] != media:
                # Not watched (still loading, or not judged): only what is already decided.
                return {"rate": None, "lighter": True, "can_step_down": False} if lighter else None
            _session, _media, pace, can_step, _scope = current
            return {"rate": pace.rate() if self._fresh() and not _scope.cancelled and pace.slow() else None,
                    "lighter": lighter,
                    "can_step_down": can_step and not lighter}

    def slow_rate(self, session) -> float | None:
        """The measured rate while ``session`` converts slower than playback, else None (#10650)."""
        with self._lock:
            current = self._current
            if current is None or current[0] is not session or not self._fresh() or not current[2].slow():
                return None
            return current[2].rate()

    def step_down(self, media: str, *, require_slow: bool = False) -> bool:
        """Remember the lighter picture, once; automatic requests need current evidence."""
        with self._lock:
            if media in self._lighter:
                return False
            current = self._current
            if require_slow and (current is None or current[1] != media
                                 or not current[3] or current[4].cancelled
                                 or not self._fresh() or not current[2].slow()):
                return False  # the queued request may outlive the slow sample or LOAD
            while len(self._lighter) >= MEMORY:
                del self._lighter[next(iter(self._lighter))]
            self._lighter[media] = None
        error_log.log("Encoder slower than playback; restarting once with the lighter picture")
        return True
