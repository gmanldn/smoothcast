"""GTK-free availability of transport actions from controller state (issue #458).

The web room must not depend on the desktop's GTK widget sensitivity: a control
that has not been refreshed since the receiver changed state would wrongly
reject (or accept) a remote command. These pure predicates derive availability
from the same state the desktop controls are refreshed from, so the desktop and
the web remote share one source of truth and cannot drift apart.
"""
from __future__ import annotations


def receiver_online(device_state: str) -> bool:
    """A receiver is usable unless it is reported offline."""
    return device_state != "OFFLINE"


def playback_active(session: object, external: bool) -> bool:
    """True while a receiver session or an externally-started cast is live."""
    return bool(session is not None and getattr(session, "state", None) is not None) or bool(external)


def local_preview_ready(preview_path: object, session: object, external: bool) -> bool:
    """True when a local file is open for preview and no receiver owns playback."""
    return preview_path is not None and session is None and not external


def can_play_pause(device_state: str, session: object, external: bool,
                   preview_path: object, busy: bool) -> bool:
    active = playback_active(session, external)
    local = local_preview_ready(preview_path, session, external)
    return not busy and ((receiver_online(device_state) and active) or local)


def can_stop(device_state: str, session: object, external: bool, preview_path: object,
             busy: bool, dlna_cancel: object, *, restart_pending: bool = False) -> bool:
    if busy:
        return dlna_cancel is not None or (restart_pending and session is not None and not external)
    active = playback_active(session, external)
    local = local_preview_ready(preview_path, session, external)
    return (receiver_online(device_state) and active) or local


def can_volume(device_state: str, volume_available: bool) -> bool:
    """Volume and mute share one availability rule: online and controllable."""
    return receiver_online(device_state) and bool(volume_available)


def can_seek(session: object, external: bool, known: bool, busy: bool, duration: object) -> bool:
    """Seeking needs a live, non-external stream with a known positive duration."""
    return (session is not None and not external and bool(known) and not busy
            and bool(duration))


def can_select_audio_track(session: object, external: bool, busy: bool, media: object) -> bool:
    """Track selection needs cached tracks for the exact active, restartable session."""
    state = getattr(session, "state", None)
    tracks = getattr(media, "audio_streams", ()) if media is not None else ()
    return bool(session is not None and state is not None and not external and not busy
                and getattr(session, "mode", None) != "dlna" and tracks
                and str(getattr(media, "path", "")) == getattr(state, "file", None))


def can_select_subtitle_track(session: object, external: bool, busy: bool, media: object) -> bool:
    """Embedded-subtitle selection needs cached text tracks for the exact active session."""
    state = getattr(session, "state", None)
    tracks = getattr(media, "subtitle_tracks", ()) if media is not None else ()
    text = [track for track in tracks if getattr(track, "is_supported", False)]
    return bool(session is not None and state is not None and not external and not busy
                and getattr(session, "mode", None) != "dlna" and text
                and str(getattr(media, "path", "")) == getattr(state, "file", None))


def can_adjust_picture(session: object, external: bool, busy: bool, media: object) -> bool:
    """Colour adjustment needs the exact active, restartable local session."""
    state = getattr(session, "state", None)
    return bool(session is not None and state is not None and not external and not busy
                and getattr(session, "mode", None) != "dlna" and media is not None
                and str(getattr(media, "path", "")) == getattr(state, "file", None))


def can_adjust_audio_delay(session: object, external: bool, busy: bool, media: object) -> bool:
    """Lip-sync needs a local film in hand: the live session or the selected media."""
    state = getattr(session, "state", None)
    return bool(not busy and not external
                and (getattr(state, "file", "") or getattr(media, "path", "")))
