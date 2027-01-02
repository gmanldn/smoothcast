"""Bounded route label for portal request timing (#4131). Pure: no HTTP, no GTK.

Labels come only from the fixed route table, never from the request path, so the
metric-name set is a small constant. Unmatched, malformed or hostile paths are ``other``.
"""
from __future__ import annotations

from urllib.parse import urlsplit

import portal_routing

_GROUPS = {
    "page": ("page", "nodes_page", "screen_page", "openapi", "silence", "companion_page",
             "companion_archive", "donate_page"),
    "status": ("status", "events", "config", "session", "login", "profile", "launch_tab_release",
               "flows"),
    "search": ("search", "search_stream", "search_magnets", "search_magnets_stream", "search_youtube",
               "libraries"),
    "media": ("media", "share_download", "preview", "cover", "browser_range_poll", "browser_range_reply",
              "youtube_queue_image", "external_candidate_art"),
    "upload": ("upload_target", "upload_announce", "upload_probe", "upload", "upload_complete",
               "upload_chunk", "upload_cancel"),
    "mesh": ("mesh", "mesh_events", "mesh_heartbeat", "mesh_profiles", "mesh_diagram",
             "mesh_library", "mesh_file", "mesh_subtitles"),
    "action": ("action", "mix_projects", "room_rename", "room_access", "host_receivers", "transcript", "subtitle_open", "link_jobs",
               "link_jobs_cancel", "link_jobs_retry", "link_jobs_remove", "link_jobs_watch",
               "link_jobs_playback", "link_jobs_inspect", "pool", "pool_action", "network",
               "share_create", "share_pull", "share_pull_pause", "share_pull_status",
               "survey", "survey_prefs", "settings", "settings_shared", "settings_update", "magnet_settings",
               "magnet_settings_update", "find_watch", "find_suggest", "find_playlist", "find_links", "tmdb_settings", "tmdb_settings_update", "state_import",
               "media_server_films", "media_server_players", "media_server_play", "media_server_queue", "media_server_progress", "media_server_settings",
               "export_bundle", "update_status",
               "update_apply", "screens", "screen_create", "screen", "screen_command",
               "screen_delete", "sender", "sender_session", "external_identify",
               "external_confirm", "external_forget"),
}
_HANDLER_LABEL = {h: label for label, hs in _GROUPS.items() for h in hs}
OTHER = "other"
LABELS = frozenset(_GROUPS) | {OTHER}
# latency_stats.MAX_METRICS is shared (app/startup/shutdown/portal series): keep this set small.
PREFIX = "portal.request."


def classify(method: object, path: object) -> str:
    """Fixed label for a request; query strings and ids never reach the result."""
    if not isinstance(method, str) or not isinstance(path, str):
        return OTHER
    try:
        bare = urlsplit(path).path
    except ValueError:
        return OTHER
    route = portal_routing.match("GET" if method == "HEAD" else method, bare)
    return _HANDLER_LABEL.get(route.handler, OTHER) if route else OTHER


def record(stats, name: str, method: object, path: object, ms: float) -> None:
    """Record the aggregate series and, for non-stream requests, the labelled one."""
    stats.record(name, ms)
    if name == "portal.request":
        stats.record(PREFIX + classify(method, path), ms)
