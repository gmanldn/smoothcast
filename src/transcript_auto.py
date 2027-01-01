"""Start the live transcript by itself once the host has asked for that (#10178). GTK-free.

Off by default. One attempt per cast of a film file on this computer: a Stop, a refusal or
switching the setting off is final for that cast. YouTube captions are never fetched here,
because that is a request to another company and keeps its own button."""
from __future__ import annotations

import pathlib

import error_log
import portal_transcript
from settings import PlaybackSettings


def enabled(w) -> bool:
    return PlaybackSettings.from_config(getattr(w, "cfg", None) or {}).auto_transcript


def watch(w) -> None:
    """Every status publish. Builds the speech engine only for a host who opted in."""
    try:
        if enabled(w):
            _start_once(w)
        elif w._speech is not None:
            w._speech.stop_auto()
    except Exception:  # noqa: BLE001 - captions must never stop the status publish
        error_log.log("Starting the transcript automatically failed", exc_info=True,
                      code="cast.backend_failure")


def _start_once(w) -> None:
    with portal_transcript._owner_settled(w.owner, 0) as settled:
        if not settled:
            return  # the owner is mid-change: the next publish judges it
        room, cast = w.owner.room.snapshot()["playback"], w.owner.cast_session
    item = room["item"]
    if room["owner"] != "core" or room["status"] == "idle" or not item or w._auto_tried == (item, cast):
        return
    display = w.owner.playback_display(item)
    if display is None or display[0] is None:
        return  # still preparing: there is no position to start from yet
    if not pathlib.Path(item).is_file():
        w._auto_tried = (item, cast)
        return
    engine = w.speech
    if not engine.ready():
        return  # not an attempt: it starts by itself once the speech engine is installed
    w._auto_tried = (item, cast)
    import transcript_sound  # first use: not at daemon import (import budget)
    # As a press of Start: the soundtrack the TV plays, and a text read while the film waited in Up Next.
    engine.start_auto((item, cast), lambda: transcript_sound.start(w, engine, {}, item, display[0]))
