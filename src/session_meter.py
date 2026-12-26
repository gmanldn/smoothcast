"""The level meter of a windowless receiver owner's one loaded stream (#9441)."""
from __future__ import annotations

import functools
import pathlib
import threading

import audio_monitor
import error_log
import live_levels

# Said on the page instead of empty bars: these sources never pass through our decoder.
YOUTUBE_NOTE = "No level meter for YouTube: the TV fetches and plays this itself, so SmoothCast never hears it."
RELAY_NOTE = "No level meter: SmoothCast could not read the stream it is sending to the TV."


def external_note(app: object, *, playing: bool = True) -> str:
    """Why another app's cast has no meter: its sound never passes through SmoothCast."""
    name = app.strip() if isinstance(app, str) and app.strip() else "another app"
    state = "is playing this on the TV" if playing else "is open on the TV"  # presence proves no playback
    return f"No level meter: {name} {state}, so SmoothCast never hears it."


class _OutputMonitor(audio_monitor.AudioMonitor):
    """Meter the HLS stream already on disk, for sources no second read may open.

    The segments hold the processed output on the stream's own clock, so no chain
    is applied again and source positions are mapped onto that clock.
    """

    def __init__(self, speed: float = 1.0) -> None:
        super().__init__()
        self._speed, self._start = speed, 0.0

    def start(self, media_path, chain, *, offset: float = 0.0, audio_track_index: int = 0,
              reference=None, input_args: tuple[str, ...] = ()) -> None:
        self._start = offset
        # From the first segment, not the live edge: window 0 is stream second 0.
        super().start(media_path, [], input_args=("-live_start_index", "0"))

    def sample_at(self, position: float):
        return super().sample_at((position - self._start) / self._speed)


def _output_playlist(session: object) -> pathlib.Path | None:
    """This session's local playlist, only while it still holds the stream's first segment."""
    state = getattr(session, "state", None)
    if getattr(state, "mode", None) != "transcode":
        return None
    import streamer  # first use: not at daemon import (import budget)
    name, _pattern = streamer._hls_names_from_url(str(getattr(state, "stream_url", "")))
    if not name:
        return None
    path = streamer.ROOT / name
    try:
        with path.open("rb") as handle:
            head = handle.read(4096).decode("ascii", "replace")
    except OSError:
        return None
    return path if "#EXT-X-MEDIA-SEQUENCE:0" in head.splitlines() else None


def _output_only(payload: dict | None) -> dict | None:
    """Label an output reading; with no source to compare, it has no dynamics."""
    if payload is None:
        return None
    payload.pop("dynamics", None)
    for row in payload.get("frames", ()):
        row[5:9] = [None] * 4  # in_l, in_r, net gain, gain reduction
    payload["provenance"] = "output_sent"
    return payload


class SessionMeter:
    """The meter for the one loaded stream of a windowless receiver owner (#9441).

    Status is built on several threads while a LOAD or STOP retires the stream, so
    every access is locked; a meter is only ever read for the session it measured.
    """

    def __init__(self, levels_factory=live_levels.Levels) -> None:
        self._factory = levels_factory
        self._levels: live_levels.Levels | None = None
        self._session: object = None
        self._output = False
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
            self._adopt(levels, session, output=False)

    def start_output(self, session: object) -> None:
        """Meter what is sent to the TV, from the segments on disk; never raises."""
        try:
            path = _output_playlist(session)
            if path is None:
                return
            state = getattr(session, "state", None)
            offset, speed = getattr(state, "offset", 0.0), getattr(state, "speed", 1.0)
            if not isinstance(speed, (int, float)) or not speed > 0:
                speed = 1.0
            levels = self._factory(monitor_factory=functools.partial(_OutputMonitor, speed))
            started = levels.start(path, [], offset=offset if isinstance(offset, (int, float)) else 0.0)
        except Exception:  # noqa: BLE001 - a meter is decoration: it must never refuse a LOAD
            error_log.log(error_log.site_tag("level_meter") + "Receiver output meter did not start",
                          exc_info=True, code="runtime.background_job_failed")
            return
        if started:
            self._adopt(levels, session, output=True)

    def metering(self, session: object) -> bool:
        with self._lock:
            return self._levels is not None and session is self._session

    def _adopt(self, levels: live_levels.Levels, session: object, *, output: bool) -> None:
        with self._lock:
            previous, self._levels, self._session, self._output = self._levels, levels, session, output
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
            payload = self._levels.resting() if paused else self._levels.payload(position)
            return _output_only(payload) if self._output else payload
