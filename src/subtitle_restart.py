"""Fail-closed subtitle selection for a receiver HLS restart.

The old stream must remain owned and intact until the selected external or
embedded subtitle source is confirmed usable. This module never touches GTK
or the receiver and should be called from the existing background worker.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import streamer
import subtitle_delay
import subtitle_encoding


@dataclass(frozen=True)
class RestartSubtitles:
    external: Path | None
    burn: bool
    embedded_index: int | None
    delay_ms: int = 0


def validate_restart(state: Any, media: streamer.MediaInfo,
                     delay_ms: int | None = None,
                     embedded_override: int | None = None, *,
                     uploaded_override: Path | None = None) -> RestartSubtitles:
    """Resolve exactly the previous caption choice without choosing another.

    An explicit ``embedded_override`` (a web/desktop track switch) wins over the
    saved subtitle mode; otherwise the previous choice is preserved. Missing or
    invalid explicit tracks are errors *before* the active session is torn down.
    The source's currently-preferred or forced track is not substituted for a
    saved selection because doing so alters the film.
    """
    if uploaded_override is not None and (state is None or embedded_override is not None):
        raise streamer.StreamError("Uploaded subtitles require an active source and an exclusive selection")
    if state is None:
        return RestartSubtitles(None, False, None)
    # An explicit delay wins; otherwise keep the delay the stream was using.
    delay = subtitle_delay.normalize(
        getattr(state, "subtitle_delay_ms", 0) if delay_ms is None else delay_ms)
    # Never normalise the filename: spaces are legal subtitle path bytes.
    saved = (str(uploaded_override) if uploaded_override is not None
             else "" if embedded_override is not None
             else str(getattr(state, "subs", "") or ""))
    selected = (-1 if uploaded_override is not None else
                embedded_override if embedded_override is not None
                else getattr(state, "embedded_subtitle_index", -1))
    if type(selected) is not int or selected < -1:
        raise streamer.StreamError("Saved embedded subtitle index is invalid; select a track again")
    if saved and selected >= 0:
        raise streamer.StreamError("Conflicting subtitle selections; choose one track before restarting")

    path: Path | None = None
    burn = bool(getattr(state, "burn_subs", False))
    if saved:
        path = Path(saved).expanduser()
        if (path.suffix.lower() not in streamer.SUBTITLE_EXTS
                or not path.is_file()):
            raise streamer.StreamError(
                f"Selected subtitle file is missing or unsupported: {path.name}; "
                "original playback was preserved"
            )
        if uploaded_override is not None:
            # This is an internal, privately staged path, not a remote path parameter.
            # Validate again before any receiver teardown. No file contents in errors.
            try:
                if path.suffix != ".srt":
                    raise subtitle_encoding.SubtitleEncodingError("Expected canonical SRT")
                raw = subtitle_encoding._read_regular(path, subtitle_encoding.MAX_UPLOAD_BYTES + 1)
                if subtitle_encoding.normalize_uploaded_sidecar(raw, ".srt") != raw:
                    raise subtitle_encoding.SubtitleEncodingError("Noncanonical uploaded subtitles")
            except (OSError, subtitle_encoding.SubtitleEncodingError) as exc:
                raise streamer.StreamError(
                    "Uploaded subtitle file is no longer valid; original playback was preserved"
                ) from exc
        # A saved non-receiver subtitle format must never silently disappear
        # if an old state record accidentally carries burn_subs=False.
        burn = burn or path.suffix.lower() not in streamer.CAST_SUBTITLE_EXTS
        # A receiver-side sidecar cannot be time-shifted: burn it in instead.
        burn = burn or delay != 0

    embedded: int | None = None
    if selected >= 0:
        tracks = getattr(media, "subtitle_tracks", []) or []
        matches = [track for track in tracks
                   if track.index == selected and track.is_supported]
        if len(matches) != 1:
            raise streamer.StreamError(
                "Previously selected embedded subtitle track is no longer "
                "available; original playback was preserved"
            )
        embedded = selected
        burn = True

    return RestartSubtitles(path, burn, embedded, delay)
