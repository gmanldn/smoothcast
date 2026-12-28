"""Desktop ⇄ web room state parity table (#628).

The desktop publishes its GTK-owned playback state as the room status document
built in ``cast_portal.PortalMixin._portal_handle``; ``portal_status`` publishes
it and ``GET /api/status`` serves it. This GTK-free module is the single
declaration of every desktop-visible state field: the room snapshot key it is
published under, the desktop source that produces it, its units, whether the
value is source-time or wall-clock, and what ``null`` means.

The static ratchet in ``tests/test_state_parity.py`` fails when the desktop
status document gains or loses a field without this table changing, and when the
room change-detector observes a field the desktop does not publish.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StateField:
    """One desktop-visible state field and its room-snapshot mapping."""

    snapshot: str  # room snapshot key (desktop status-document key)
    desktop: str   # desktop source/attribute that produces the value
    units: str     # value shape and units
    clock: str     # "source" | "source/wall" | "none"
    null: str      # meaning of a null/empty value


FIELDS: tuple[StateField, ...] = (
    StateField("cast_feedback", "self._cast_feedback", "dict | null", "none",
               "null unless the last cast feedback belongs to the current receiver"),
    StateField("cast_recovery", "self._retry.web_offer()", "dict | null", "none",
               "null unless the latest failed cast has a still-safe one-click recovery"),
    StateField("title", "self.np_title", "display text", "none",
               "empty when no media is selected"),
    StateField("receiver", "self._device()", "receiver identity string | null", "none",
               "null when no receiver is selected"),
    StateField("state", "self.device_state", "raw receiver enumeration", "none",
               "UNKNOWN when the receiver does not report a reliable state"),
    StateField("state_label", "state_labels.present(self.device_state)", "display text", "none",
               "never null; falls back to the UNKNOWN presentation"),
    StateField("state_short", "state_labels.present(self.device_state).short", "display text", "none",
               "never null; falls back to the UNKNOWN presentation"),
    StateField("state_description", "state_labels.present(self.device_state).accessible",
               "accessible description", "none",
               "never null; falls back to the UNKNOWN presentation"),
    StateField("state_icon", "state_labels.present(self.device_state).icon", "icon name", "none",
               "never null; falls back to the UNKNOWN presentation"),
    StateField("position", "self.tracker.value()", "seconds", "source",
               "null when the source position is unknown"),
    StateField("duration", "self.tracker.duration or self.media.duration", "seconds", "source",
               "0 when the source duration is unknown"),
    StateField("media_kind", "self.media.has_video / is_audio_only", "video | audio | \"\"", "none",
               "empty when the media kind is unknown"),
    StateField("audio_tracks", "self.media.audio_streams (current session media)",
               "list of {index, label} (max 32) | empty", "none",
               "empty unless the current media owns the receiver session"),
    StateField("selected_audio_track", "self.session.state.audio_track_index",
               "integer stream index", "none",
               "-1 when no session owns the receiver"),
    StateField("can_select_audio_track", "action_state.can_select_audio_track(...)",
               "capability boolean", "none",
               "never null; false without audio tracks, while external or busy"),
    StateField("subtitle_tracks", "self.media.subtitle_tracks (current session media)",
               "list of {index, label} (max 32) | empty", "none",
               "empty unless the current media owns the receiver session"),
    StateField("selected_subtitle_track", "self.session.state.embedded_subtitle_index",
               "integer stream index", "none",
               "-1 when no session owns the receiver"),
    StateField("can_select_subtitle_track", "action_state.can_select_subtitle_track(...)",
               "capability boolean", "none",
               "never null; false without text tracks, while external or busy"),
    StateField("picture", "picture_adjustments.for_path(self.cfg, media.path)",
               "{picture_brightness, picture_contrast, picture_saturation, picture_hue}",
               "none", "neutral defaults when no film owns the receiver"),
    StateField("picture_bounds", "picture_adjustments.BOUNDS", "{key: [low, high]}", "none",
               "static ranges for the four colour controls"),
    StateField("can_adjust_picture", "action_state.can_adjust_picture(...)",
               "capability boolean", "none",
               "never null; false without a matching local session, while external or busy"),
    StateField("can_adjust_audio_delay", "portal_commands.audio_sync_capabilities(self)",
               "capability boolean", "none",
               "never null; false while busy, external or without a local film in hand"),
    StateField("ab_repeat", "ab_repeat_marks.view(self.ab_repeat)",
               "{a, b source seconds | null, a_label, b_label}", "source",
               "null only when the host has no A–B loop state; a and b are null until marked"),
    StateField("rate", "self.tracker.rate", "source seconds per wall second", "source/wall",
               "clamped to 1.0 outside 0.05–4.0"),
    StateField("volume", "castctl.volume_percent(self.device_info)", "receiver percent (0–100)",
               "none", "0 when the receiver volume is unavailable"),
    StateField("muted", "castctl.volume_muted(self.device_info)", "receiver mute boolean | null",
               "none", "null when the receiver has not reported a mute state"),
    StateField("queue", "self._portal_queue_status()", "ordered Up Next entry list", "none",
               "empty list when Up Next is empty"),
    StateField("queue_total", "len(self.queue)", "integer", "none",
               "full Up Next length; the queue list is capped at 100 entries"),
    StateField("queue_playing_id", "playing_queue_id(self.queue, self.now_playing)", "opaque queue id",
               "none", "null when nothing plays or the playing item is not in Up Next"),
    StateField("queue_revision", "self._portal_observe_queue()", "monotonic integer", "none",
               "advances on any ordered Up Next change"),
    StateField("library_copies", "self._portal_copy_status()", "library copy status list", "none",
               "empty list when no library copies are tracked"),
    StateField("active", "self.session is not None or self.external", "boolean", "none",
               "never null; false when nothing owns the receiver"),
    StateField("busy", "self.busy", "boolean", "none",
               "never null; true while a command is in flight"),
    StateField("preparing", "self.busy and self._dlna_cancel is not None", "boolean", "none",
               "never null; true while a cancellable preparation runs"),
    StateField("can_stop", "action_state.can_stop(...)", "capability boolean", "none",
               "never null; false when the action is unavailable"),
    StateField("can_play_pause", "action_state.can_play_pause(...)", "capability boolean", "none",
               "never null; false when the action is unavailable"),
    StateField("can_seek", "session + tracker.known", "capability boolean", "none",
               "never null; false when the receiver cannot seek"),
    StateField("music_autogain", "self.cfg['music_autogain']", "boolean preference", "none",
               "never null; false when the preference is unset"),
    StateField("accent", "accent.normalize(self.cfg['accent'])", "accent preset id", "none",
               "never null; defaults to the built-in accent"),
    StateField("audio_revision", "settings_catalog.audio_revision(self.cfg)", "opaque token", "none",
               "never null; changes when a shared sound setting changes"),
    StateField("network_activity", "network_activity.portal_entries(...)", "activity entry list",
               "none", "empty list when there is no network activity"),
    StateField("session_id", "self._portal_fence.snapshot()", "fence session id | null", "none",
               "null when no command fence exists yet"),
    StateField("revision", "self._portal_fence.snapshot()", "monotonic integer | null", "none",
               "null when no command fence exists yet"),
    StateField("can_delay_subtitles", "portal_commands.subtitle_capabilities(self)", "capability boolean", "none",
               "never null; false when idle, busy, external or no subtitle track"),
    StateField("can_toggle_subtitles", "portal_commands.subtitle_capabilities(self)", "capability boolean", "none",
               "never null; false without a sidecar track, when burned in, or on DLNA"),
    StateField("media_size", "external_media_labels(self.device_info)", "display text", "none",
               "empty when the receiver reports no size"),
    StateField("media_details", "external_details(self.device_info)", "display text", "none",
               "empty when the receiver reports no details"),
    StateField("length_label", "fmt_time(runtime[1]) | Live | Length unknown", "display text", "source",
               "'Length unknown' when the receiver reports no duration"),
    StateField("chapters", "self.media.chapters", "list of {start seconds, title} | absent", "none",
               "absent for external playback or media without chapters"),
    StateField("skip_marks", "skip_segments.for_playback(self.media.chapters, self.media.duration)",
               "list of {kind, label, start seconds, end seconds} | absent", "none",
               "absent for external playback or when no chapter names an intro or recap"),
    StateField("skip_auto", "self.cfg['skip_intro_auto']", "boolean | absent", "none",
               "absent whenever skip_marks is absent"),
    StateField("stream_health", "stream_health.read_snapshot(cache_dir)", "measured health dict | absent", "source/wall",
               "absent when no measurement exists"),
    StateField("levels", "live_levels.status_payload(host, position)", "stereo dBFS payload dict | null", "none",
               "null before the first analysed window, while another app plays, or with no local meter"),
    StateField("recovery", "recovery_view.view(self._stream_watchdog.status())",
               "recovery banner dict {show, level, title, detail, stage}", "none",
               "show=false (a hidden banner) when no recovery state is measured"),
)

BY_KEY = {field.snapshot: field for field in FIELDS}


def keys() -> frozenset[str]:
    """The room snapshot keys the desktop publishes and this table declares."""
    return frozenset(BY_KEY)
