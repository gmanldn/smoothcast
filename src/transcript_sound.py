"""Which soundtrack of a film the transcript reads: the one people hear, or another the host picks."""
from __future__ import annotations

from typing import Any

import portal_tracks
import transcript_track
import transcript_words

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


def start(w: Any, engine: Any, payload: dict[str, Any], item: str, position: float) -> str:
    """Read the soundtrack asked for, or the one the TV plays. What is already read stays."""
    media = casting(w.owner, item)
    known, sound, asked = rows(media), payload.get("sound"), transcript_words.language(payload)
    if sound is None:
        sound = engine.sound if engine.holds(item, engine.sound) else heard(media)
    elif sound not in [row["index"] for row in known]:
        return UNKNOWN
    again = payload.get("again") is True
    if engine.holds(item, sound, asked) and not again:
        return ""
    read = transcript_track.find(item, sound)
    if read is not None and (again or asked not in (None, read.asked)):
        if read.finished and (lacking := engine.short_of_memory()):
            return lacking  # the text stays until another can be begun
        transcript_track.drop(read)  # read again, perhaps as another language
    elif read is not None and read.finished:  # while the film was waiting in the queue
        engine.load(read)
        return ""
    return engine.start(item, position, w.owner.playback_duration(item), w.speech_ffmpeg(), sound=sound, asked=asked or "",
                        others=max(0, len(known) - 1),
                        label=next((row["label"] for row in known if row["index"] == sound), ""))
