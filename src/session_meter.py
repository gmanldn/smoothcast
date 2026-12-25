"""The level meter of a windowless receiver owner's one loaded stream (#9441)."""
from __future__ import annotations

import threading

import error_log
import live_levels

# Said on the page instead of empty bars: these sources never pass through our decoder.
YOUTUBE_NOTE = "No level meter for YouTube: the TV's own app plays the sound."
RELAY_NOTE = "No level meter for media streamed from another device or browser."


class SessionMeter:
    """The meter for the one loaded stream of a windowless receiver owner (#9441).

    Status is built on several threads while a LOAD or STOP retires the stream, so
    every access is locked; a meter is only ever read for the session it measured.
    """

    def __init__(self, levels_factory=live_levels.Levels) -> None:
        self._factory = levels_factory
        self._levels: live_levels.Levels | None = None
        self._session: object = None
        self._lock = threading.Lock()

    def start(self, path: object, session: object) -> None:
        """Meter ``path`` through the chain this session's encoder runs; never raises."""
        state, chain = getattr(session, "state", None), getattr(session, "audio_chain", None)
        if state is None or not isinstance(chain, list) or path is None:
            return
        try:
            offset, track = getattr(state, "offset", 0.0), getattr(state, "audio_track_index", 0)
            levels = self._factory()
            started = levels.start(path, list(chain),
                                   offset=offset if isinstance(offset, (int, float)) else 0.0,
                                   audio_track_index=track if type(track) is int and track >= 0 else 0,
                                   stage=live_levels.compressor_stage(chain))
        except Exception:  # noqa: BLE001 - a meter is decoration: it must never refuse a LOAD
            error_log.log(error_log.site_tag("level_meter") + "Receiver level meter did not start",
                          exc_info=True, code="runtime.background_job_failed")
            return
        if started:
            with self._lock:
                previous, self._levels, self._session = self._levels, levels, session
            if previous is not None:
                previous.stop()

    def stop(self, session: object) -> None:
        with self._lock:
            if session is None or session is not self._session:
                return
            levels, self._levels, self._session = self._levels, None, None
        if levels is not None:
            levels.stop()

    def view(self, session: object, position: object, *, paused: bool) -> dict | None:
        with self._lock:
            if self._levels is None or session is not self._session:
                return None
            return self._levels.resting() if paused else self._levels.payload(position)
