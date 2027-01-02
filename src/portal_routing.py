"""Declarative portal route table (#689 first slice). Pure: no HTTP, no GTK.

Each ``Route`` names the method, an exact path or prefix, and the policy the handler
applies (auth, CSRF, throttle class). ``match`` is the single lookup so policy lives in
data instead of scattered ``if path == ...`` chains. Unwired until ``portal.py`` dispatches
through it; the table mirrors the current ``do_GET``/``do_POST`` order.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: str
    prefix: bool = False
    auth: bool = True
    csrf: bool = False
    throttle: str = ""
    # OpenAPI component name, ``none`` for deliberately bodyless operations,
    # or ``debt`` while the legacy payload contract is being documented.
    body_schema: str | None = None


def _get(path, handler, **kw):
    return Route("GET", path, handler, **kw)


def _post(path, handler, **kw):
    return Route("POST", path, handler, csrf=kw.pop("csrf", True), **kw)


def _put(path, handler, **kw):
    return Route("PUT", path, handler, csrf=kw.pop("csrf", True), **kw)


def _delete(path, handler, **kw):
    return Route("DELETE", path, handler, csrf=kw.pop("csrf", True), **kw)


ROUTES: tuple[Route, ...] = (
    _get("/", "page", auth=False),
    _get("/index.html", "page", auth=False),
    _get("/nodes", "nodes_page", auth=False),
    _get("/api/openapi.json", "openapi", auth=False),
    _get("/silence.wav", "silence", auth=False),
    _get("/api/config", "config", auth=False),
    _get("/api/session", "session", throttle="read"),  # cookie-checked by its own handler
    _get("/api/libraries", "libraries", throttle="read"),
    _get("/api/libraries/", "libraries", prefix=True, throttle="read"),
    _get("/api/search/stream", "search_stream", throttle="read"),
    _get("/api/search", "search", throttle="read"),
    # Peer replication: no session cookie; library_replication rate-limits by peer address (#410).
    _get("/mesh/library/", "mesh_library", prefix=True, auth=False),
    _get("/mesh/file/", "mesh_file", prefix=True, auth=False),  # peer bytes by content key, no session
    _get("/mesh/subtitles/", "mesh_subtitles", prefix=True, auth=False),  # answers the mesh's own computers only
    _get("/api/events", "events"),
    _get("/api/status", "status", throttle="read"),
    _get("/api/browser-source/", "browser_range_poll", prefix=True, throttle="upload"),
    _put("/api/browser-source/", "browser_range_reply", prefix=True, throttle="upload", body_schema="none"),
    _post("/api/login", "login", auth=False, csrf=False, body_schema="Login"),
    # sendBeacon cannot set headers: the launcher-tab token in the body is the credential (#6920).
    _post("/api/launch-tab/release", "launch_tab_release", auth=False, csrf=False, body_schema="LaunchRelease"),
    _post("/api/uploads/target", "upload_target", throttle="upload", body_schema="none"),
    _post("/api/uploads/announce", "upload_announce", throttle="upload", body_schema="UploadAnnounce"),
    _post("/api/uploads/probe", "upload_probe", throttle="upload", body_schema="UploadProbe"),
    _post("/api/uploads", "upload", throttle="upload", body_schema="UploadStart"),
    _post("/api/share", "share_create", throttle="mutation", body_schema="ShareCreate"),
    _post("/api/share/pull", "share_pull", throttle="mutation", body_schema="SharePull"),
    _post("/api/share/pull/", "share_pull_pause", prefix=True, throttle="mutation", body_schema="none"),
    _get("/api/share/pull/", "share_pull_status", prefix=True, throttle="read"),
    _post("/api/search/magnets", "search_magnets", throttle="mutation", body_schema="MagnetSearch"),
    _post("/api/search/magnets/stream", "search_magnets_stream",
          throttle="mutation", body_schema="MagnetSearch"),
    _post("/api/find/suggest", "find_suggest", throttle="suggest", body_schema="FindSuggest"),
    _post("/api/find/playlist", "find_playlist", throttle="mutation", body_schema="FindPlaylist"),
    _post("/api/find/watch", "find_watch", throttle="mutation", body_schema="FindWatch"),
    # The home's own Jellyfin or Emby server (#493); pictures come through /api/libraries/servers/poster.
    _post("/api/servers/films", "media_server_films", throttle="suggest", body_schema="ServerFilms"),
    _post("/api/servers/players", "media_server_players", throttle="view", body_schema="ServerPlayers"),
    _post("/api/servers/play", "media_server_play", throttle="mutation", body_schema="ServerPlay"),
    _post("/api/servers/queue", "media_server_queue", throttle="mutation", body_schema="ServerQueue"),
    _post("/api/servers/progress", "media_server_progress", throttle="mutation", body_schema="ServerProgress"),
    _post("/api/settings/servers", "media_server_settings", throttle="mutation", body_schema="ServerSettings"),
    _get("/api/settings/tmdb", "tmdb_settings", throttle="read"),
    _post("/api/settings/tmdb", "tmdb_settings_update", throttle="mutation", body_schema="TmdbKey"),
    _post("/api/search/youtube", "search_youtube", throttle="mutation", body_schema="YouTubeSearch"),
    _post("/api/profile", "profile", throttle="mutation", body_schema="Profile"),
    _get("/api/settings", "settings", throttle="read"),
    _post("/api/settings", "settings_update", throttle="mutation", body_schema="HostSetting"),
    _get("/api/settings/shared", "settings_shared", throttle="read"),
    _get("/api/settings/magnets", "magnet_settings", throttle="read"),
    _get("/api/find/links", "find_links", throttle="read"),
    _post("/api/import", "state_import", throttle="mutation", body_schema="StateImport"),
    _post("/api/settings/magnets", "magnet_settings_update", throttle="mutation", body_schema="MagnetSettings"),
    _post("/api/action", "action", throttle="mutation", body_schema="Action"),
    _post("/api/preview", "preview", throttle="read", body_schema="Preview"),
    _post("/api/cover", "cover", throttle="read", body_schema="Cover"),
    _post("/api/mix-projects", "mix_projects", throttle="mutation", body_schema="MixProjects"),
    _post("/api/room/rename", "room_rename", throttle="mutation", body_schema="RoomName"),
    _post("/api/room/access", "room_access", throttle="mutation", body_schema="RoomAccess"),
    _post("/api/receivers", "host_receivers", throttle="mutation", body_schema="HostReceiver"),
    _post("/api/subtitles/open", "subtitle_open", throttle="mutation", body_schema="SubtitleFile"),
    _post("/api/transcript", "transcript", throttle="read", body_schema="Transcript"),
    _get("/api/link-jobs/watch", "link_jobs_watch", throttle="read"),
    _get("/api/link-jobs/thumbnail", "youtube_queue_image", throttle="read"),
    _post("/api/link-jobs", "link_jobs", throttle="mutation", body_schema="LinkStart"),
    _post("/api/link-jobs/inspect", "link_jobs_inspect", throttle="mutation", body_schema="TorrentFile"),
    _post("/api/link-jobs/playback", "link_jobs_playback", throttle="mutation", body_schema="YouTubeQueue"),
    _post("/api/link-jobs/cancel", "link_jobs_cancel", throttle="mutation", body_schema="LinkCancel"),
    _post("/api/link-jobs/retry", "link_jobs_retry", throttle="mutation", body_schema="LinkRetry"),
    _post("/api/link-jobs/remove", "link_jobs_remove", throttle="mutation", body_schema="LinkRemove"),
    _get("/api/mesh", "mesh", throttle="read"),
    _get("/api/mesh/events", "mesh_events"),
    _get("/api/mesh/heartbeat", "mesh_heartbeat", throttle="read"),
    _get("/api/mesh/profiles", "mesh_profiles", throttle="read"),
    _get("/api/mesh/diagram.svg", "mesh_diagram", throttle="read"),
    _get("/api/export", "export_bundle", throttle="read"),
    _get("/api/update", "update_status", throttle="read"),
    _post("/api/update", "update_apply", throttle="mutation", body_schema="none"),
    _post("/api/uploads/", "upload_complete", prefix=True, throttle="upload", body_schema="none"),
    _put("/api/uploads/", "upload_chunk", prefix=True, throttle="upload", body_schema="none"),
    _delete("/api/uploads/", "upload_cancel", prefix=True, throttle="upload", body_schema="none"),
    _get("/api/screens", "screens", throttle="read"),
    _post("/api/screens", "screen_create", throttle="mutation", body_schema="debt"),
    _get("/api/screens/", "screen", prefix=True, throttle="read"),
    _post("/api/screens/", "screen_command", prefix=True, throttle="mutation", body_schema="debt"),
    _delete("/api/screens/", "screen_delete", prefix=True, throttle="mutation", body_schema="none"),
    # Answered beside the screens' own requests, hence the shared handler name.
    _post("/api/subtitles/text", "screen_command", throttle="read", body_schema="SubtitleText"),
    _get("/api/media/", "media", prefix=True),
    _get("/api/pool", "pool", throttle="read"),
    _post("/api/pool", "pool_action", throttle="mutation", body_schema="PoolAction"),
    _get("/api/network", "network", throttle="read"),
    _get("/api/survey", "survey", throttle="read"),
    _get("/api/flows", "flows", throttle="read"),
    _post("/api/survey", "survey_prefs", throttle="mutation", body_schema="SurveyPrefs"),
    _get("/screen", "screen_page", auth=False),
    _get("/donate", "donate_page", auth=False),
    _get("/share/", "share_download", prefix=True, auth=False),
    # Companion extension (#4241): session cookie checked by portal_sender_http, which
    # also admits a browser-extension Origin; the CSRF token is still required.
    _get("/companion", "companion_page", auth=False),
    _get("/companion/smoothcast-companion.zip", "companion_archive", auth=False),
    _get("/api/external/artwork", "external_candidate_art", throttle="read"),
    _post("/api/external/identify", "external_identify", throttle="mutation", body_schema="ExternalIdentify"),
    _post("/api/external/confirm", "external_confirm", throttle="mutation", body_schema="ExternalConfirm"),
    _post("/api/external/forget", "external_forget", throttle="mutation", body_schema="none"),
    _get("/api/sender/session", "sender_session"),
    _post("/api/sender/bind", "sender", body_schema="SenderBind"),
    _post("/api/sender/report", "sender", body_schema="SenderReport"),
    _post("/api/sender/release", "sender", body_schema="SenderRelease"),
)


def match(method: str, path: str, routes: tuple[Route, ...] = ROUTES) -> Route | None:
    """First route whose method and path fit; exact beats prefix regardless of order."""
    prefix_hit = None
    for r in routes:
        if r.method != method:
            continue
        if not r.prefix and r.path == path:
            return r
        if r.prefix and prefix_hit is None and path.startswith(r.path):
            prefix_hit = r
    return prefix_hit


# One path, read and change operations (#9022): the handler charges these after it parses the body.
BODY_THROTTLED = frozenset({"update_apply", "mix_projects"})
_UPDATE_READS = frozenset({"threads", "failures", "console", "store_notice"})


def body_throttle(handler: str, body: dict) -> str:
    """``view`` only for a listed read-only operation; everything else is a ``mutation``."""
    action, op = body.get("action"), body.get("op")
    if handler == "mix_projects":
        read = op in ("list", "get")
    else:
        read = ((isinstance(action, str) and action in _UPDATE_READS)
                or (action in ("playback", "folders", "plex_move") and op == "state"))
    return "view" if read else "mutation"


def public_paths(routes: tuple[Route, ...] = ROUTES) -> set[str]:
    return {r.path for r in routes if not r.auth and not r.prefix}
