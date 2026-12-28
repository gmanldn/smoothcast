"""GTK-free portal status document (#2007 step 2).

``cast_portal._portal_handle("status")`` used to build this inline on the GTK
window. ``build`` now takes a ``StatusHost`` port (the receiver status view plus
queue, scheduler-owned state and config) and the already-resolved title text, so
a headless owner serves the identical document. Nothing here imports ``gi``.
"""
from __future__ import annotations

import pathlib
from typing import Protocol

import ab_repeat_marks
import action_state
import castctl
from cast_portal_queue import playing_queue_id
import live_levels
import media_names
import network_activity
import portal_commands
import portal_picture
import portal_track_choices
import portal_tracks
import recovery_view
import settings
import settings_catalog
import state_labels


class StatusHost(Protocol):
    """What the status document reads; MainWindow and headless owners both fit."""

    cfg: dict
    queue: list
    now_playing: str | None
    session: object
    external: bool
    busy: bool
    device_info: dict | None
    device_state: str
    tracker: object

    def _device(self) -> str: ...
    def _device_host(self, name: str) -> object: ...
    def _portal_timing(self) -> tuple[float | None, float]: ...
    def _portal_queue_status(self) -> list[dict]: ...
    def _portal_observe_queue(self) -> int: ...
    def _portal_copy_status(self) -> list[dict]: ...


def display_title(host: StatusHost, title: str) -> str:
    """The widget title, else a human title cleaned from the playing file name."""
    if not title and host.now_playing:
        # A release filename is never a title: show what a person would call the film.
        name = pathlib.Path(host.now_playing).name
        return media_names.clean_title(name) or name
    return title


def _tracks(host: StatusHost, media: object) -> dict:
    session = host.session
    session_state = getattr(session, "state", None) if session is not None else None
    media_matches = bool(media is not None and session_state is not None
                         and str(getattr(media, "path", "")) == session_state.file)
    fence = getattr(host, "_portal_fence", None)
    generation = fence.snapshot()[0] if fence is not None else ""
    media_key = str(getattr(media, "path", "")) if media is not None else ""
    audio_raw = portal_tracks.audio_tracks(media, media_matches)
    subtitle_raw = portal_tracks.subtitle_tracks(media, media_matches)
    choices = portal_track_choices.choices(
        media, media_matches, media_key=media_key, generation=generation,
        audio_selected=(getattr(session_state, "audio_track_index", -1)
                        if session_state is not None else -1),
        subtitle_selected=(getattr(session_state, "embedded_subtitle_index", -1)
                           if session_state is not None else -1))
    picture, bounds, can_adjust = portal_picture.picture_state(host, media, media_matches)
    return {
        "audio_tracks": choices["audio"],
        "selected_audio_track": next((t["id"] for t in choices["audio"] if t["selected"]), "off"),
        "can_select_audio_track": bool(audio_raw and action_state.can_select_audio_track(
            session, host.external, host.busy, media)),
        "subtitle_tracks": choices["subtitle"],
        "selected_subtitle_track": next(
            (t["id"] for t in choices["subtitle"] if t["selected"]), "off"),
        "can_select_subtitle_track": bool(subtitle_raw and action_state.can_select_subtitle_track(
            session, host.external, host.busy, media)),
        "picture": picture, "picture_bounds": bounds, "can_adjust_picture": can_adjust,
    }


def _controls(host: StatusHost, active: bool) -> dict:
    cancel = getattr(host, "_dlna_cancel", None)
    return {
        "preparing": bool(host.busy and cancel is not None),
        "can_stop": action_state.can_stop(
            host.device_state, host.session, host.external, None, host.busy, cancel,
            restart_pending=getattr(host, "_restart_token", None) is not None),
        "can_play_pause": active and action_state.can_play_pause(
            host.device_state, host.session, host.external, None, host.busy),
        "can_seek": bool(active and host.session is not None and not host.busy
                         and not host.external and host.tracker.known),
    }


def _recovery_offer(host) -> dict | None:
    """One-click recovery for the latest failed cast (#3062); never raises."""
    feedback = getattr(host, "_cast_feedback", None)
    retry = getattr(host, "_retry", None)
    if not (feedback and feedback.get("state") == "failed" and hasattr(retry, "web_offer")):
        return None
    try:
        return retry.web_offer()
    except Exception:  # noqa: BLE001 - status must never fail because of an optional offer
        return None


def build(host: StatusHost, *, title: str) -> dict:
    """The full status document for one poll; reads host state, never mutates it."""
    position, duration = host._portal_timing()
    title = display_title(host, title)
    queue = host._portal_queue_status()
    active = bool(host.session is not None or host.external)
    feedback = getattr(host, "_cast_feedback", None)
    media = getattr(host, "media", None) if active and not host.external else None
    kind = ("video" if getattr(media, "has_video", False) else
            "audio" if getattr(media, "is_audio_only", False) else "")
    can_delay_subtitles, can_toggle_subtitles = portal_commands.subtitle_capabilities(host)
    can_adjust_audio_delay, _audio_delay_ms = portal_commands.audio_sync_capabilities(host)
    label = state_labels.present(host.device_state)
    state = {
        "can_adjust_audio_delay": can_adjust_audio_delay,
        "can_delay_subtitles": can_delay_subtitles,
        "can_toggle_subtitles": can_toggle_subtitles,
        "cast_feedback": (feedback if feedback and feedback.get("receiver") == host._device()
                          else None),
        "cast_recovery": _recovery_offer(host),
        "title": title, "receiver": host._device(), "state": host.device_state,
        "state_label": label.label, "state_short": label.short,
        "state_description": label.accessible, "state_icon": label.icon,
        "position": position, "duration": duration, "media_kind": kind,
        # Source seconds per wall second. The tracker is authoritative,
        # not HLS segment timestamps or a browser-side playback guess.
        "rate": host.tracker.rate if 0.05 <= host.tracker.rate <= 4.0 else 1.0,
        "volume": castctl.volume_percent(host.device_info),
        "muted": (castctl.volume_muted(host.device_info)
                  if "volume_muted" in (host.device_info or {}) else None),
        "queue": queue, "queue_total": len(host.queue),
        "queue_revision": host._portal_observe_queue(),
        "queue_playing_id": playing_queue_id(host.queue, host.now_playing) if active else None,
        "library_copies": host._portal_copy_status(),
        "active": active, "busy": bool(host.busy),
        "recovery": recovery_view.view(
            getattr(getattr(host, "_stream_watchdog", None), "status", lambda: None)()),
        **_controls(host, active),
        **_tracks(host, media),
        "ab_repeat": ab_repeat_marks.view(host.ab_repeat) if getattr(host, "ab_repeat", None) is not None else None,
        "music_autogain": settings.AudioSettings.from_config(host.cfg).music_autogain,
        "accent": settings.AppearanceSettings.from_config(host.cfg).accent,
        "audio_revision": settings_catalog.audio_revision(host.cfg),  # open pages re-read on a change (#10336)
        "network_activity": network_activity.portal_entries(
            getattr(host, "_network_activity_entries", []),
            host._device_host(host._device()),
            getattr(host, "_network_activity_updated", None)),
        # Live master-output meters (#5042): the payload for the window under the
        # current playback position, or null when nothing local is metered.
        "levels": live_levels.status_payload(host, position),
    }
    fence = getattr(host, "_portal_fence", None)
    if fence is not None:
        state["session_id"], state["revision"], _owner = fence.snapshot()
    return state
