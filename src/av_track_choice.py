"""Audio and embedded-subtitle track selection for the active local session (#635).

Extracted from ``cast_av`` so the AV controller stays within its readability
budget. GTK-free logic against the window; the caller owns the GTK thread.
"""
from __future__ import annotations

from cast_widgets import save_config


def apply_audio_track_choice(w, choice: int) -> bool:
    """Apply a web-selected audio stream index to the exact active local session."""
    if (type(choice) is not int or not -1 <= choice <= 4096
            or w._syncing or w.media is None or w.external or w.busy):
        return False
    session = w.session
    state = getattr(session, "state", None)
    path = str(w.media.path)
    if (session is None or state is None or state.file != path
            or session.mode == "dlna"):
        return False
    tracks = getattr(w.media, "audio_streams", ())
    if choice != -1 and not any(
            type(getattr(track, "index", None)) is int
            and track.index == choice for track in tracks):
        return False
    saved = w.cfg.get("audio_track_by_file")
    if not isinstance(saved, dict):
        saved = {}
    if (saved.get(path, -1) == choice
            and getattr(state, "audio_track_index", -1) == choice):
        return True
    saved[path] = choice
    w.cfg["audio_track_by_file"] = saved
    save_config(w.cfg)
    w._refresh_direct_note()
    position = w.tracker.value() or 0.0
    w.busy = True
    w._refresh_controls()
    w.tracker.device_update(position, w.media.duration)
    w._restart_at(session, position, audio_track_override=choice)
    w.toast("Switching audio track at current film position…")
    return True


def apply_subtitle_track_choice(w, choice: int) -> bool:
    """Apply a web-selected embedded subtitle index to the exact active local session."""
    if (type(choice) is not int or not -1 <= choice <= 4096
            or w._syncing or w.media is None or w.external or w.busy):
        return False
    session = w.session
    state = getattr(session, "state", None)
    path = str(w.media.path)
    if (session is None or state is None or state.file != path
            or session.mode == "dlna"):
        return False
    tracks = [track for track in getattr(w.media, "subtitle_tracks", ())
              if getattr(track, "is_supported", False)]
    if choice != -1 and not any(
            type(getattr(track, "index", None)) is int
            and track.index == choice for track in tracks):
        return False
    saved = w.cfg.get("subtitle_track_by_file")
    if not isinstance(saved, dict):
        saved = {}
    if (saved.get(path, -1) == choice
            and getattr(state, "embedded_subtitle_index", -1) == choice):
        return True
    saved[path] = choice
    w.cfg["subtitle_track_by_file"] = saved
    if choice >= 0:
        w.cfg["subs"] = "embedded"
    save_config(w.cfg)
    w._refresh_direct_note()
    position = w.tracker.value() or 0.0
    w.busy = True
    w._refresh_controls()
    w.tracker.device_update(position, w.media.duration)
    w._restart_at(session, position, embedded_subtitle_override=choice)
    w.toast("Switching subtitle track at current film position…")
    return True
