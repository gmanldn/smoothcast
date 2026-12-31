"""Which soundtrack of a film the transcript reads: the one people hear, or another the host picks."""
from __future__ import annotations

from typing import Any

import portal_tracks

UNKNOWN = "This film has no such soundtrack. Choose one from the list."


def rows(media: Any) -> list[dict[str, Any]]:
    """Every soundtrack as ``{"index", "label"}``; empty while the film is not known."""
    return portal_tracks.audio_tracks(media, media is not None)


def heard(media: Any) -> int:
    """The soundtrack the TV or speaker is given when nobody chose one."""
    if not getattr(media, "audio_streams", None):
        return 0
    import streamer  # a film is casting, so it is loaded already; not at daemon import (import budget)
    track = streamer.preferred_audio_track(media)
    return 0 if track is None else track.index


def casting(owner: Any, item: str) -> Any:
    """What is known of the film on the TV, or None."""
    read = getattr(owner.bound_port(), "preview_media", None)
    return read(item) if read is not None else None


def ending(silent: bool, others: int) -> str:
    """How a finished reading ended, when it found nothing."""
    more = " Choose another soundtrack to read that one instead." if others else ""
    return ("This soundtrack is silent." if silent else "No speech was found in this soundtrack.") + more
