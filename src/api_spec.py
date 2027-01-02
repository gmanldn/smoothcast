"""OpenAPI 3.1 description of the room HTTP API (issue #434).

Hand-written and framework-free. ``tests/test_openapi_contract.py`` fails when a
route is added to the portal without being described here (and vice versa).
Served at ``GET /api/openapi.json`` and mirrored in ``docs/api/openapi.json``.
"""
from __future__ import annotations

import json
import re
import settings_catalog

API_VERSION = "1.10"  # bumped only when the HTTP contract changes

JSON = "application/json"
ERR = {"description": "Error", "content": {JSON: {"schema": {"$ref": "#/components/schemas/Error"}}}}


def _op(summary: str, *, auth: bool = True, method_body: str | None = None,
        params: list[dict] | None = None, ok: str = "Success", content: str = JSON,
        csrf: bool = False, tag: str = "room") -> dict:
    op: dict = {"summary": summary, "tags": [tag],
                "responses": {"200": {"description": ok, "content": {content: {}}}, "4XX": ERR}}
    if params:
        op["parameters"] = params
    if method_body:
        op["requestBody"] = {"required": True, "content": {JSON: {"schema": {
            "$ref": f"#/components/schemas/{method_body}"}}}}
    security: list[dict] = []
    if auth:
        security = [{"session": []}] + ([{"csrf": []}] if csrf else [])
    op["security"] = security or [{}]
    return op


def _p(name: str, where: str = "query", required: bool = False, desc: str = "") -> dict:
    return {"name": name, "in": where, "required": required or where == "path",
            "description": desc, "schema": {"type": "string"}}


PATHS: dict[str, dict] = {
    "/": {"get": _op("The web remote (HTML)", auth=False, content="text/html")},
    "/api/config": {"get": _op("Pre-login room settings (pin_required, name)", auth=False)},
    "/api/login": {"post": _op("Join the room; returns a session cookie and CSRF token",
                               auth=False, method_body="Login")},
    "/api/launch-tab/release": {"post": _op("A closing launcher tab frees its browser-tab lease (host computer only)",
                                            auth=False, method_body="LaunchRelease")},
    "/api/session": {"get": _op("Resume an existing session after a reload")},
    "/api/profile": {"post": _op("Rename yourself in the room", csrf=True, method_body="Profile")},
    "/api/mix-projects": {"post": _op("Named mix projects: list and get for any member; create, save, rename, switch "
                                      "and apply host choices from the host computer only",
                                      csrf=True, method_body="MixProjects")},
    "/api/room/rename": {"post": _op("Rename the shared room from its host computer",
                                      csrf=True, method_body="RoomName")},
    "/api/receivers": {"post": _op("List, select or scan shared receivers; manual addresses and private diagnostics require host access",
                                    csrf=True, method_body="HostReceiver")},
    "/api/subtitles/open": {"post": _op("Open an SRT or WebVTT subtitle file for the film being cast",
                                         csrf=True, method_body="SubtitleFile")},
    "/api/transcript": {"post": _op("Read the live transcript (local speech or YouTube captions); start, stop, TV captions and install are host only",
                                    csrf=True, method_body="Transcript")},
    "/api/room/access": {"post": _op("Remove one guest or sign everyone out, from the host computer",
                                      csrf=True, method_body="RoomAccess")},
    "/api/settings": {
        "get": _op("Read the host's safe appearance settings", tag="settings"),
        "post": _op("Update one allowlisted setting; guests with room:write may change Audio keys, every other key is host-only",
                     csrf=True,
                     method_body="HostSetting", tag="settings")},
    "/api/settings/shared": {
        "get": _op("Read the shared media and appearance settings; host-only admin keys are never included",
                    tag="settings")},
    "/api/settings/magnets": {
        "get": _op("Read host magnet settings: addons, trackers and their measurements", tag="settings"),
        "post": _op("Save host magnet settings, change one addon or indexer, or test the DHT", csrf=True, method_body="MagnetSettings", tag="settings")},
    "/api/settings/tmdb": {
        "get": _op("Read whether an optional TMDB key is configured (never the key)", tag="settings"),
        "post": _op("Set or clear the optional TMDB key (write-only, host only)", csrf=True,
                    method_body="TmdbKey", tag="settings")},
    "/api/settings/servers": {
        "post": _op("List, sign in to or remove the home's own media servers (host only; never returns a token)",
                    csrf=True, method_body="ServerSettings", tag="settings")},
    "/api/servers/films": {"post": _op("Search or list films on the home's own media servers",
                                       csrf=True, method_body="ServerFilms", tag="search")},
    "/api/servers/players": {"post": _op("Apps signed in to one media server that can be told to play",
                                         csrf=True, method_body="ServerPlayers", tag="search")},
    "/api/servers/play": {"post": _op("Start a server's film on one of its apps, or steer what the room started",
                                      csrf=True, method_body="ServerPlay", tag="control")},
    "/api/servers/queue": {"post": _op("Add a server's film to Up Next, to play on the room's own screens",
                                       csrf=True, method_body="ServerQueue", tag="control")},
    "/api/servers/progress": {"post": _op("Say how far a server's film is on the device that plays it by itself",
                                          csrf=True, method_body="ServerProgress", tag="control")},
    "/api/find/links": {"get": _op("List-search switches and new release titles for anyone who may search",
                                  tag="search")},
    "/api/find/suggest": {"post": _op("Find search completion from local titles; online asks Wikidata if title lookup is on",
                                      csrf=True, method_body="FindSuggest", tag="search")},
    "/api/find/playlist": {"post": _op("Match an M3U, PLS or XSPF playlist to the shared library; nothing is fetched",
                                       csrf=True, method_body="FindPlaylist", tag="search")},
    "/api/find/watch": {"post": _op("Streaming providers for a classified film or show; empty without a key",
                                    csrf=True, method_body="FindWatch", tag="search")},
    "/api/import": {"post": _op("Dry-run or apply a Jellyfin, Plex or Kodi watched-state export (host only)",
                                 csrf=True, method_body="StateImport", tag="settings")},
    "/api/subtitles/text": {"post": _op("Read a subtitle file loaded into a browser player; returns WebVTT and keeps nothing",
                                        csrf=True, method_body="SubtitleText")},
    "/api/status": {"get": _op("Playback, queue, room presence, receiver state and link acquisitions")},
    "/api/preview": {"post": {
        **_op("Request a lazy source-video still by opaque preview identifier", csrf=True,
              method_body="Preview", content="image/jpeg", ok="Cached JPEG frame"),
        "security": [{"session": [], "csrf": []}],
        "responses": {
            "200": {"description": "Cached JPEG frame", "content": {"image/jpeg": {}},
                    "headers": {"X-Preview-Position": {"schema": {"type": "number"}}}},
            "202": {"description": "Frame pending", "content": {JSON: {}}},
            "4XX": ERR}}},
    "/api/cover": {"post": {
        **_op("Request the loaded local file's cover art by opaque cover identifier", csrf=True,
              method_body="Cover", content="image/jpeg", ok="Cover art image"),
        "security": [{"session": [], "csrf": []}],
        "responses": {
            "200": {"description": "Cover art image", "content": {"image/jpeg": {}, "image/png": {}, "image/webp": {}}},
            "202": {"description": "Lookup pending", "content": {JSON: {}}},
            "404": {"description": "No cover art for this media", "content": {JSON: {}}},
            "4XX": ERR}}},
    "/api/link-jobs": {"post": _op("Acquire a YouTube video or magnet into Up Next",
                                   csrf=True, method_body="LinkStart", tag="acquisition")},
    "/api/link-jobs/inspect": {"post": _op("Recognise a .torrent file as its magnet link; creates no job",
                                           csrf=True, method_body="TorrentFile", tag="acquisition")},
    "/api/link-jobs/cancel": {"post": _op("Cancel your pending or downloading acquisition",
                                          csrf=True, method_body="LinkCancel", tag="acquisition")},
    "/api/link-jobs/retry": {"post": _op("Retry an authorised failed or cancelled acquisition",
                                         csrf=True, method_body="LinkRetry", tag="acquisition")},
    "/api/link-jobs/playback": {"post": _op("Queue a YouTube video for native Cast playback without acquisition",
                                            csrf=True, method_body="YouTubeQueue", tag="acquisition")},
    "/api/link-jobs/remove": {"post": _op("Remove an authorised failed acquisition receipt",
                                          csrf=True, method_body="LinkRemove", tag="acquisition")},
    "/api/link-jobs/thumbnail": {"get": _op("Read prepared YouTube queue artwork",
        params=[_p("id", required=True, desc="Opaque committed queue item"),
                _p("v", required=True, desc="Artwork generation token")],
        content="image/jpeg", tag="acquisition")},
    "/api/link-jobs/watch": {"get": {
        **_op("Open the official YouTube player for a failed acquisition",
              params=[_p("id", desc="Opaque failed acquisition receipt"),
                      _p("queue_id", desc="Opaque committed queue item")], tag="acquisition"),
        "responses": {"303": {"description": "Official YouTube watch page",
                               "headers": {"Location": {"schema": {"type": "string"}}}},
                      "4XX": ERR}}},
    "/api/action": {"post": _op(
        "Transport and queue commands (play_pause, stop, seek, volume, next, previous, "
        "queue_play, queue_remove, queue_move, queue_next, queue_clear, queue_vote, "
        "queue_add_key, play_key)", csrf=True, method_body="Action")},
    "/api/search": {"get": _op("Search every shared library in the house", params=[
        _p("q", required=True, desc="Query; filters kind: year: artist: album:"),
        _p("limit"), _p("cursor")], tag="search")},
    "/api/search/youtube": {"post": {
        **_op("Explicit metadata-only YouTube search through an enabled isolated worker",
              csrf=True, method_body="YouTubeSearch", tag="search"),
        "security": [{"session": [], "csrf": []}]}},
    "/api/search/magnets": {"post": {
        **_op("Explicit metadata-only archive (magnet) search through the room's link service",
              csrf=True, method_body="MagnetSearch", tag="search"),
        "security": [{"session": [], "csrf": []}]}},
    "/api/search/magnets/stream": {"post": {
        **_op("Progressive magnet results and final identity from reviewed providers",
              csrf=True, method_body="MagnetSearch", content="text/event-stream", tag="search"),
        "security": [{"session": [], "csrf": []}]}},
    "/api/search/stream": {"get": _op(
        "Same search as server-sent events: results, more, done", params=[_p("q", required=True)],
        content="text/event-stream", tag="search")},
    "/api/events": {"get": _op(
        "Room state as server-sent events: one `state` event now and one per change (the playhead "
        "is not pushed; clients project it). `GET /api/status` remains the polling fallback.",
        content="text/event-stream", tag="room")},
    "/api/libraries": {"get": _op("Computers and their shared library folders", tag="search")},
    "/api/libraries/{origin}/{folder}": {"get": _op(
        "One level of a shared folder: sub-folders and files (relative paths only)",
        params=[_p("origin", "path"), _p("folder", "path"), _p("path"), _p("cursor")], tag="search")},
    "/api/mesh": {"get": _op("Snapshot of the live mesh (nodes, targets, clients)", tag="mesh")},
    "/api/mesh/events": {"get": _op("Live mesh updates (server-sent events)",
                                    content="text/event-stream", tag="mesh")},
    "/api/mesh/heartbeat": {"get": _op(
        "Dedicated primary-node heartbeat (coordinator, activities and counters)",
        tag="mesh")},
    "/api/mesh/profiles": {"get": _op("Per-node hardware profiles for the mesh panel", tag="mesh")},
    "/api/mesh/diagram.svg": {"get": _op("Rendered mesh diagram", content="image/svg+xml",
                                         tag="mesh")},
    "/api/pool": {
        "get": _op("Media known to the room: shared libraries, earlier uploads and unfinished shares",
                   params=[_p("kind", desc="video, music, pictures or other"), _p("q"), _p("cursor")],
                   tag="search"),
        "post": _op("Ask for a file again, note a wanted library item, queue or remove an earlier upload",
                    csrf=True, method_body="PoolAction", tag="search")},
    "/api/network": {"get": _op("This computer's measured LAN link and discovered SmoothCast computers",
                                tag="mesh")},
    "/api/flows": {"get": _op("Recent media flows between this computer and others: bytes, stalls and one plain cause; host only",
                              tag="mesh")},
    "/api/survey": {
        "get": _op("Site survey of other devices on the local network; addresses, models and non-SmoothCast devices are host only",
                   tag="mesh"),
        "post": _op("Turn the light local-network scan on or off (host only)", csrf=True,
                    method_body="SurveyPrefs", tag="mesh")},
    "/api/export": {"get": _op("Download queue, history, rooms and preferences as plain files (host only, no secrets)", tag="settings")},
    "/api/update": {"get": _op("One-click update availability (host only)"),
                    "post": _op("Start the one-click update, or stash a dirty checkout and update (host only)", csrf=True)},
    "/api/browser-source/{id}/poll": {"get": _op(
        "Poll the decoder range requested from this browser source", params=[_p("id", "path")], tag="uploads")},
    "/api/browser-source/{id}/{request}": {"put": _op(
        "Reply with the exact requested binary range", params=[_p("id", "path"), _p("request", "path")],
        csrf=True, tag="uploads")},
    "/api/uploads": {"post": _op("Start a resumable upload", csrf=True, method_body="UploadStart",
                                 tag="uploads")},
    "/api/share": {"post": _op("Create a LAN link for a verified storage-only upload",
                                  csrf=True, method_body="ShareCreate", tag="uploads")},
    "/api/share/pull": {"post": _op("Pull a verified share directly from its source mesh node",
                                       csrf=True, method_body="SharePull", tag="uploads")},
    "/api/share/pull/{id}": {"get": _op("Read durable direct-share transfer progress",
                                           params=[_p("id", "path")], tag="uploads")},
    "/api/share/pull/{id}/pause": {"post": _op("Pause the direct share after its current durable chunk",
                                                 params=[_p("id", "path")], csrf=True, tag="uploads")},
    "/share/{token}": {"get": _op("Download the one file authorized by a Smart Share bearer link",
                                   auth=False, params=[_p("token", "path")],
                                   content="application/octet-stream", tag="uploads")},
    "/share/{token}/qr.png": {"get": _op("QR image for the same Smart Share link", auth=False,
                                          params=[_p("token", "path")], content="image/png",
                                          tag="uploads")},
    "/api/uploads/target": {"post": _op("Pick the receiver an upload will cast to", csrf=True, tag="uploads")},
    "/api/uploads/probe": {"post": _op(
        "Ask whether a file is already in this computer's library, cache, the house or your earlier "
        "uploads before sending its bytes (answers from indexes only; never a path)",
        csrf=True, method_body="UploadProbe", tag="uploads")},
    "/api/uploads/announce": {"post": _op("Announce a browser file batch before its bytes upload",
                                          csrf=True, method_body="UploadAnnounce", tag="uploads")},
    "/api/uploads/{id}": {
        "put": _op("Send one chunk (Content-Range)", params=[_p("id", "path")], csrf=True, tag="uploads"),
        "delete": _op("Cancel an upload", params=[_p("id", "path")], csrf=True, tag="uploads")},
    "/api/uploads/{id}/complete": {"post": _op(
        "Finish an upload using its reserved delivery intent (storage_only: true for storage without playback)", params=[_p("id", "path")], csrf=True, tag="uploads")},
    "/api/screens": {"get": _op("List browser screens", tag="screens"),
                     "post": _op("Register this browser as a screen or speaker", csrf=True,
                                 tag="screens")},
    "/api/screens/quick-connect": {
        "get": _op("Whether Jellyfin apps can sign in, and which TVs show a code", tag="screens"),
        "post": _op("Sign in the TV showing this code, as the person who typed it", csrf=True,
                    method_body="TvCode", tag="screens")},
    "/api/screens/{id}": {"get": _op("Screen state", params=[_p("id", "path")], tag="screens"),
                          "delete": _op("Remove a screen", params=[_p("id", "path")], csrf=True,
                                        tag="screens")},
    "/api/screens/{id}/poll": {"get": _op("Long-poll the next screen command",
                                          params=[_p("id", "path")], tag="screens")},
    "/api/screens/{id}/report": {"post": _op("Report screen playback progress",
                                             params=[_p("id", "path")], csrf=True, tag="screens")},
    "/api/screens/{id}/command": {"post": _op("Command a screen", params=[_p("id", "path")],
                                              csrf=True, tag="screens")},
    "/api/media/{id}": {"get": _op("Ranged media bytes for a screen (HEAD supported)",
                                   params=[_p("id", "path")], content="application/octet-stream",
                                   tag="screens")},
    "/screen": {"get": _op("The screen page (HTML)", auth=False, content="text/html", tag="screens")},
    "/companion": {"get": _op("Install guide for the SmoothCast Companion browser extension (HTML)",
                              auth=False, content="text/html", tag="companion")},
    "/companion/smoothcast-companion.zip": {"get": _op(
        "The SmoothCast Companion browser extension, unpacked", auth=False,
        content="application/zip", tag="companion")},
    "/api/external/artwork": {"get": {
        **_op("Candidate artwork for the current search receipt", params=[_p("token", required=True)],
              content="image/jpeg"),
        "responses": {"200": {"description": "Success", "content": {
            "image/jpeg": {}, "image/png": {}, "image/webp": {}}}, "4XX": ERR}}},
    "/api/external/identify": {"post": _op(
        "Search film and TV catalogues for a typed title of the unrecognised stream now playing",
        csrf=True, method_body="ExternalIdentify")},
    "/api/external/confirm": {"post": _op(
        "Attach one returned candidate (and optionally the current position) to that stream",
        csrf=True, method_body="ExternalConfirm")},
    "/api/external/forget": {"post": _op("Remove the confirmed title from the stream", csrf=True)},
    "/api/sender/session": {"get": _op("The session's CSRF token, for the companion extension",
                                       tag="companion")},
    "/api/sender/bind": {"post": _op(
        "Pair the companion's chosen tab with the observed tab-mirroring session (409 when none)",
        csrf=True, method_body="SenderBind", tag="companion")},
    "/api/sender/report": {"post": _op(
        "Report the paired tab's title and clock (410 once the lease ended)",
        csrf=True, method_body="SenderReport", tag="companion")},
    "/api/sender/release": {"post": _op("Stop sharing the paired tab", csrf=True,
                                        method_body="SenderRelease", tag="companion")},
    "/nodes": {"get": _op("Fallback list of SmoothCast computers (HTML)", auth=False,
                          content="text/html")},
    "/donate": {"get": _op("Blank donation holding page (HTML)", auth=False,
                           content="text/html")},
    "/silence.wav": {"get": _op("One second of silence for lock-screen controls", auth=False,
                                content="audio/wav")},
    "/mesh/library/generation": {"get": _op("Library epoch, sequence, count, capabilities",
                                            auth=False, tag="mesh-library")},
    "/mesh/library/changes": {"get": _op("Ordered library changes since a sequence (410 when stale)",
                                         auth=False, params=[_p("epoch", required=True),
                                                             _p("since", required=True), _p("limit")],
                                         tag="mesh-library")},
    "/mesh/library/snapshot": {"get": _op("Paginated snapshot of the shared library", auth=False,
                                          params=[_p("cursor"), _p("limit")], tag="mesh-library")},
    "/mesh/library/search": {"get": _op("Search this node's shared library only", auth=False,
                                        params=[_p("q", required=True), _p("limit")],
                                        tag="mesh-library")},
    "/mesh/library/entry/{key}": {"get": _op(
        "Revalidate a shared library entry by opaque key", auth=False,
        params=[_p("key", "path"), _p("revalidate", required=True), _p("artwork"), _p("rendition")],
        tag="mesh-library")},
    "/mesh/file/{key}": {"get": _op("Ranged bytes by content key (served or proxied; HEAD supported)",
                                    auth=False, params=[_p("key", "path")],
                                    content="application/octet-stream", tag="mesh-library")},
    "/mesh/subtitles/{key}": {"get": _op("Subtitle files beside a shared film, for this mesh's own computers only",
                                         auth=False, params=[_p("key", "path")], tag="mesh-library")},
    "/mesh/subtitles/{key}/{id}": {"get": _op("One of those files as it is", auth=False,
                                              params=[_p("key", "path"), _p("id", "path")],
                                              content="application/octet-stream", tag="mesh-library")},
    "/api/openapi.json": {"get": _op("This document", auth=False)},
}

# Capability required to call each route, declared beside the route table so a
# test can fail any route that lacks one. ``None`` means the route is open to
# anyone who reaches the LAN listener (no session, no capability). State-changing
# routes additionally require the session cookie and CSRF token already declared
# in ``PATHS``; this is the authorization layer on top of authentication.
ROUTE_CAPABILITIES: dict[tuple[str, str], str | None] = {
    # Public: open to any peer on the trusted home LAN.
    ("/", "get"): None,
    ("/api/config", "get"): None,
    ("/api/login", "post"): None,
    ("/api/launch-tab/release", "post"): None,
    ("/api/openapi.json", "get"): None,
    ("/share/{token}", "get"): None,
    ("/share/{token}/qr.png", "get"): None,
    ("/silence.wav", "get"): None,
    ("/screen", "get"): None,
    ("/nodes", "get"): None,
    ("/donate", "get"): None,
    ("/companion", "get"): None,
    ("/companion/smoothcast-companion.zip", "get"): None,
    # Mesh library reads are public and read-only.
    ("/mesh/library/generation", "get"): None,
    ("/mesh/library/changes", "get"): None,
    ("/mesh/library/snapshot", "get"): None,
    ("/mesh/library/search", "get"): None,
    ("/mesh/library/entry/{key}", "get"): None,
    ("/mesh/file/{key}", "get"): None,
    ("/mesh/subtitles/{key}", "get"): None,
    ("/mesh/subtitles/{key}/{id}", "get"): None,
    # Authenticated read: a paired session cookie.
    ("/api/session", "get"): "room:read",
    ("/api/status", "get"): "room:read",
    ("/api/preview", "post"): "room:read",
    ("/api/subtitles/text", "post"): "room:read",
    ("/api/cover", "post"): "room:read",
    ("/api/search", "get"): "room:read",
    ("/api/search/stream", "get"): "room:read",
    ("/api/events", "get"): "room:read",
    ("/api/libraries", "get"): "room:read",
    ("/api/libraries/{origin}/{folder}", "get"): "room:read",
    ("/api/mesh", "get"): "mesh:read",
    ("/api/mesh/events", "get"): "mesh:read",
    ("/api/mesh/heartbeat", "get"): "mesh:read",
    ("/api/mesh/profiles", "get"): "mesh:read",
    ("/api/mesh/diagram.svg", "get"): "mesh:read",
    ("/api/export", "get"): "room:host",
    ("/api/update", "get"): "room:read",
    ("/api/pool", "get"): "room:read",
    ("/api/network", "get"): "mesh:read",
    ("/api/survey", "get"): "mesh:read",
    ("/api/flows", "get"): "room:host",
    ("/api/survey", "post"): "room:host",
    ("/api/screens", "get"): "room:read",
    ("/api/screens/quick-connect", "get"): "room:read",
    ("/api/screens/quick-connect", "post"): "room:write",
    ("/api/screens/{id}", "get"): "room:read",
    ("/api/screens/{id}/poll", "get"): "room:read",
    ("/api/media/{id}", "get"): "media:read",
    # State-changing: cookie plus CSRF token.
    ("/api/profile", "post"): "room:write",
    ("/api/mix-projects", "post"): "room:write",
    ("/api/room/rename", "post"): "room:host",
    ("/api/room/access", "post"): "room:host",
    ("/api/receivers", "post"): "room:write",
    ("/api/subtitles/open", "post"): "room:write",
    ("/api/transcript", "post"): "room:read",  # start/control: host, in the handler
    ("/api/settings", "get"): "room:host",
    ("/api/settings", "post"): "room:write",  # non-audio keys: host, checked in the handler
    ("/api/import", "post"): "room:host",
    ("/api/settings/shared", "get"): "room:read",
    ("/api/settings/magnets", "get"): "room:host",
    ("/api/settings/magnets", "post"): "room:host",
    ("/api/settings/tmdb", "get"): "room:host",
    ("/api/settings/tmdb", "post"): "room:host",
    ("/api/settings/servers", "post"): "room:host",
    ("/api/servers/films", "post"): "room:read",
    ("/api/servers/players", "post"): "room:read",
    ("/api/servers/play", "post"): "room:write",
    ("/api/servers/queue", "post"): "room:write",
    ("/api/servers/progress", "post"): "room:write",
    ("/api/find/links", "get"): "link:search",
    ("/api/find/suggest", "post"): "link:search",
    ("/api/find/watch", "post"): "link:search",
    ("/api/find/playlist", "post"): "link:search",
    ("/api/action", "post"): "room:write",
    ("/api/pool", "post"): "room:write",
    ("/api/share", "post"): "room:write",
    ("/api/share/pull", "post"): "room:write",
    ("/api/share/pull/{id}", "get"): "room:read",
    ("/api/share/pull/{id}/pause", "post"): "room:write",
    ("/api/screens", "post"): "room:write",
    ("/api/screens/{id}", "delete"): "room:write",
    ("/api/screens/{id}/report", "post"): "room:write",
    ("/api/screens/{id}/command", "post"): "room:write",
    ("/api/update", "post"): "room:write",
    ("/api/external/artwork", "get"): "room:read",
    ("/api/external/identify", "post"): "room:write",
    ("/api/external/confirm", "post"): "room:write",
    ("/api/external/forget", "post"): "room:write",
    # Companion extension: session cookie, CSRF token, extension Origin (portal_sender_http).
    ("/api/sender/session", "get"): "room:write",
    ("/api/sender/bind", "post"): "room:write",
    ("/api/sender/report", "post"): "room:write",
    ("/api/sender/release", "post"): "room:write",
    # Uploads.
    ("/api/browser-source/{id}/poll", "get"): "uploads:manage",
    ("/api/browser-source/{id}/{request}", "put"): "uploads:manage",
    ("/api/uploads", "post"): "uploads:create",
    ("/api/uploads/target", "post"): "uploads:create",
    ("/api/uploads/announce", "post"): "uploads:create",
    ("/api/uploads/probe", "post"): "uploads:create",
    ("/api/uploads/{id}", "put"): "uploads:manage",
    ("/api/uploads/{id}", "delete"): "uploads:manage",
    ("/api/uploads/{id}/complete", "post"): "uploads:manage",
    # Link acquisition.
    ("/api/link-jobs", "post"): "link:acquire",
    ("/api/link-jobs/inspect", "post"): "link:acquire",
    ("/api/link-jobs/cancel", "post"): "link:acquire",
    ("/api/link-jobs/retry", "post"): "link:acquire",
    ("/api/link-jobs/remove", "post"): "link:acquire",
    ("/api/link-jobs/playback", "post"): "link:acquire",
    ("/api/link-jobs/watch", "get"): "link:acquire",
    ("/api/link-jobs/thumbnail", "get"): "room:read",
    ("/api/search/youtube", "post"): "link:search",
    ("/api/search/magnets", "post"): "link:search",
    ("/api/search/magnets/stream", "post"): "link:search",
}


def _template_pattern(path: str) -> re.Pattern:
    return re.compile("^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path)) + "$")


_TEMPLATES = tuple((_template_pattern(path), method, cap)
                   for (path, method), cap in ROUTE_CAPABILITIES.items() if "{" in path)


def required_capability(path: str, method: str) -> str | None:
    """The capability a caller must hold to invoke ``method`` on ``path``.

    ``None`` means the route is open to anyone who reaches the LAN listener
    (no session, no capability). State-changing routes additionally require the
    session cookie and CSRF token already declared in ``PATHS``. Concrete request
    paths (``/api/uploads/abc/complete``) resolve through the ``{param}``
    templates so a parameterised route cannot silently fall through to open.
    """
    method = method.lower()
    exact = ROUTE_CAPABILITIES.get((path, method))
    if exact is not None or (path, method) in ROUTE_CAPABILITIES:
        return exact
    for pattern, tmpl_method, cap in _TEMPLATES:
        if tmpl_method == method and pattern.match(path):
            return cap
    return None


SCHEMAS = {
    "Error": {"type": "object", "properties": {"ok": {"const": False}, "error": {"type": "string"}}},
    "Login": {"type": "object", "properties": {
        "name": {"type": "string", "maxLength": 40}, "pin": {"type": "string", "pattern": "^[0-9]{6}$"}}},
    "LaunchRelease": {"type": "object", "required": ["token"], "properties": {
        "token": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}},
    "MixProjects": {"type": "object", "required": ["op"], "properties": {
        "op": {"enum": ["list", "get", "create", "save", "rename", "switch", "apply"]},
        "id": {"type": "string"}, "name": {"type": "string", "maxLength": 80},
        "base_revision": {"type": "integer", "minimum": 1},
        "media": {"type": "array", "items": {"type": "string"}, "maxItems": 500},
        "mix": {"type": "object"}, "subtitle": {"type": "object"}, "presentation": {"type": "object"}}},
    "UploadAnnounce": {"type": "object", "required": ["files"], "properties": {
        "files": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "size": {"type": "integer", "minimum": 0},
            "queue": {"type": "boolean"}}}}}},
    "Profile": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}},
    "Preview": {"type": "object", "required": ["preview_id", "position"],
                "additionalProperties": False, "properties": {
                    "preview_id": {"type": "string", "minLength": 32, "maxLength": 32},
                    "position": {"type": "number", "minimum": 0, "maximum": 86400},
                    "exact": {"type": "boolean"}}},
    "ExternalIdentify": {"type": "object", "additionalProperties": False, "required": ["query"],
                         "properties": {"query": {"type": "string", "minLength": 2, "maxLength": 120}}},
    "ExternalConfirm": {"type": "object", "additionalProperties": False, "required": ["choice"],
                        "properties": {"choice": {"type": "integer", "minimum": 0, "maximum": 3},
                                       "position": {"type": ["number", "null"], "minimum": 0}}},
    "SenderBind": {"type": "object", "additionalProperties": False, "properties": {
        "expect": {"type": "string", "maxLength": 32,
                   "description": "Renew only for this previously paired session"}}},
    "SenderReport": {"type": "object", "additionalProperties": False,
                     "required": ["token", "sequence", "title", "duration", "position", "paused", "rate"],
                     "properties": {
                         "token": {"type": "string", "maxLength": 64},
                         "sequence": {"type": "integer", "minimum": 0},
                         "title": {"type": ["string", "null"], "maxLength": 200},
                         "duration": {"type": ["number", "null"], "exclusiveMinimum": 0},
                         "position": {"type": ["number", "null"], "minimum": 0},
                         "paused": {"type": "boolean"},
                         "rate": {"type": "number", "minimum": 0.05, "maximum": 4}}},
    "SenderRelease": {"type": "object", "additionalProperties": False, "required": ["token"],
                      "properties": {"token": {"type": "string", "maxLength": 64}}},
    "Cover": {"type": "object", "required": ["cover_id"], "additionalProperties": False, "properties": {
        "cover_id": {"type": "string", "minLength": 32, "maxLength": 32}}},
    "RoomName": {"type": "object", "required": ["name"], "properties": {
        "name": {"type": "string", "maxLength": 40}}},
    "HostReceiver": {"type": "object", "required": ["op"], "properties": {
        "op": {"type": "string", "enum": ["add", "scan", "check", "clear_activity", "check_film", "list", "select"]},
        "address": {"type": "string", "maxLength": 64},
        "id": {"type": "string", "maxLength": 128}}},
    "SubtitleFile": {"type": "object", "additionalProperties": False,
        "required": ["name", "data", "expected_session_id"], "properties": {
            "name": {"type": "string", "description": "file name ending in .srt or .vtt"},
            "data": {"type": "string", "description": "the file, base64; at most 5 MiB decoded"},
            "expected_session_id": {"type": "string", "description": "the playback the person was looking at"}}},
    "Transcript": {"type": "object", "required": ["op"], "properties": {
        "op": {"type": "string", "enum": ["status", "cues", "whole", "rename", "correct", "start", "start_full", "stop", "install", "install_cancel",
                                          "tv_on", "tv_off", "forget", "kept", "forget_all", "model", "model_get"]},
        "again": {"type": "boolean", "description": "start_full: read a finished recording once more; its text goes"},
        "film": {"type": "string", "maxLength": 64, "description": "cues, correct, start_full and stop: a queue item's id, for its transcript instead of the one of what is playing"},
        "cast_session": {"type": "integer", "description": "required by start_full of what is playing: the cast the host reviewed"},
        "sound": {"type": "integer", "minimum": 0, "description": "start_full: the soundtrack to read; without it, the one the TV plays"},
        "language": {"type": "string", "maxLength": 7, "description": "start_full: the language spoken, \"\" to recognise it; zh-Hans and zh-Hant also say how Chinese is written"},
        "line": {"type": "integer", "minimum": 0, "description": "correct: which line of the transcript token, in arrival order"},
        "text": {"type": "string", "maxLength": 500, "description": "correct: its words; none remove the line"},
        "fixes": {"type": "integer", "minimum": 0, "description": "cues: corrections already read"},
        "speaker": {"type": "integer", "minimum": 0, "maximum": 99},
        "name": {"type": "string", "maxLength": 80},
        "token": {"type": "integer", "minimum": 0}, "since": {"type": "integer", "minimum": 0}}},
    "SubtitleText": {"type": "object", "additionalProperties": False, "required": ["kind", "data"], "properties": {
        "kind": {"type": "string", "enum": ["srt", "vtt", "ass", "ssa"]},
        "encoding": {"type": "string", "description": "a code from the list the reply carries; empty to detect it"},
        "data": {"type": "string", "description": "the file, base64, up to 5 MB"}}},
    "SurveyPrefs": {"type": "object", "additionalProperties": False, "required": ["scan"],
                    "properties": {"scan": {"type": "boolean"}}},
    "RoomAccess": {"type": "object", "required": ["op"], "properties": {
        "op": {"type": "string", "enum": ["remove", "sign_out_all", "lock", "unlock", "status"]},
        "participant_id": {"type": "string", "maxLength": 64},
        "confirmed": {"type": "boolean"}}},
    "StateImport": {"type": "object", "additionalProperties": False,
        "required": ["source", "data"], "properties": {
            "source": {"type": "string", "enum": ["jellyfin", "plex", "kodi"]},
            "data": {"type": "string", "description": "base64 of the export file"},
            "apply": {"type": "boolean", "description": "false (default) is a dry run"}}},
    "HostSetting": {"type": "object", "required": ["key", "value"], "properties": {
        "key": {"type": "string", "enum": sorted(settings_catalog.HOST_CONTROLS)},
        "value": {}}},
    "Action": {"type": "object", "required": ["action"], "properties": {
        "action": {"type": "string"}, "value": {}, "id": {"type": "string"},
        "key": {"type": "string", "pattern": "^qh:[0-9a-f]{32}$"},
        "position": {"type": "integer", "minimum": 0,
                     "description": "queue_move by place; needs queue_revision"},
        **{name: {"type": "string", "minLength": 1, "maxLength": 64, "description": text}
           for name, text in (
               ("before_id", "queue_move: land directly above this item; no queue_revision needed"),
               ("after_id", "queue_move: land directly below this item; no queue_revision needed"),
               ("prev_id", "queue_move fallback: the item above the drop"),
               ("next_id", "queue_move fallback: the item below the drop"))},
        "queue_revision": {"type": "integer"}, "queue_command_id": {"type": "string"}}},
    "YouTubeSearch": {"type": "object", "required": ["q"], "properties": {
        "q": {"type": "string", "minLength": 1, "maxLength": 200},
        "offset": {"type": "integer", "minimum": 0, "maximum": 90}}},
    "MagnetSettings": {"type": "object", "additionalProperties": False,
        "description": "Every setting (dht, webtorrent, result_limit, trackers), or one addon action, indexer action or DHT test alone. An indexer key is write-only.",
        "properties": {
            "dht": {"type": "boolean"}, "webtorrent": {"type": "boolean"},
            "result_limit": {"type": "integer", "minimum": 1, "maximum": 50},
            "trackers": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 256}},
            "test_trackers": {"type": "boolean"},
            "find_features": {"type": "object", "maxProperties": 12,
                              "additionalProperties": {"type": "boolean"}},
            "addon": {"type": "object", "additionalProperties": False, "required": ["action", "url"], "properties": {
                "action": {"type": "string", "enum": ["install", "remove", "switch", "test"]},
                "url": {"type": "string", "maxLength": 2048}, "on": {"type": "boolean"}}},
            "test_dht": {"type": "boolean"},
            "indexer": {"type": "object", "additionalProperties": False, "required": ["action"], "properties": {
                "action": {"type": "string", "enum": ["save", "test", "switch", "sites", "categories", "remove", "find", "connect", "ignore"]},
                "kind": {"type": "string", "enum": ["prowlarr", "other"]},
                "sites": {"type": "array", "maxItems": 100, "items": {"type": "integer"}},
                "id": {"type": "string", "maxLength": 16}, "name": {"type": "string", "maxLength": 40},
                "address": {"type": "string", "maxLength": 512}, "key": {"type": "string", "maxLength": 256},
                "on": {"type": "boolean"},
                "categories": {"type": "array", "maxItems": 5, "items": {"type": "integer"}}}}}},
    "TmdbKey": {"type": "object", "additionalProperties": False, "required": ["key"], "properties": {
        "key": {"type": "string", "maxLength": 64}}},
    "ServerFilms": {"type": "object", "properties": {
        "q": {"type": "string", "maxLength": 100}, "server": {"type": "string", "maxLength": 64},
        "show": {"type": "string", "maxLength": 64}, "offset": {"type": "integer", "minimum": 0},
        "list": {"type": "string", "enum": ["latest", "unfinished", "everything"]}}},
    "ServerPlayers": {"type": "object", "required": ["server"], "properties": {
        "server": {"type": "string", "maxLength": 64}}},
    "ServerPlay": {"type": "object", "required": ["server", "player"], "properties": {
        "server": {"type": "string", "maxLength": 64}, "player": {"type": "string", "maxLength": 64},
        "film": {"type": "string", "maxLength": 64},
        "action": {"type": "string", "enum": ["play", "pause", "resume", "seek", "stop", "next"]},
        "value": {"type": "number", "minimum": 0, "maximum": 86400, "description": "Seconds, for play and seek"},
        "replace": {"type": "boolean"}}},
    "ServerQueue": {"type": "object", "required": ["server", "film"], "properties": {
        "server": {"type": "string", "maxLength": 64}, "film": {"type": "string", "maxLength": 64},
        "start": {"type": "integer", "enum": [0], "description": "0 plays from the start; left out, where the server saw it stop"}}},
    "ServerProgress": {"type": "object", "required": ["item", "play", "state", "position"], "properties": {
        "item": {"type": "string", "maxLength": 64}, "play": {"type": "integer", "minimum": 1, "maximum": 2147483647,
                                                             "description": "A number the page picks for each viewing"},
        "state": {"type": "string", "enum": ["playing", "paused", "ended", "error", "idle"]},
        "position": {"type": "number", "minimum": 0, "maximum": 604800, "description": "Seconds"}}},
    "ServerSettings": {"type": "object", "properties": {
        "op": {"type": "string", "enum": ["list", "add", "code", "check", "remove"]},
        "kind": {"type": "string", "enum": ["plex"], "description": "Left out for Jellyfin and Emby"},
        "address": {"type": "string", "maxLength": 200}, "name": {"type": "string", "maxLength": 200},
        "password": {"type": "string", "maxLength": 500}, "ticket": {"type": "string", "maxLength": 64},
        "server": {"type": "string", "maxLength": 64}}},
    "FindSuggest": {"type": "object", "required": ["q"], "properties": {
        "q": {"type": "string", "minLength": 1, "maxLength": 100}, "online": {"type": "boolean"}}},
    "FindPlaylist": {"type": "object", "required": ["text"], "properties": {
        "text": {"type": "string", "minLength": 1, "maxLength": 262144}, "name": {"type": "string", "maxLength": 255}}},
    "FindWatch": {"type": "object", "required": ["q"], "properties": {
        "q": {"type": "string", "minLength": 1, "maxLength": 200}, "kind": {"type": "string", "maxLength": 16}}},
    "MagnetSearch": {"type": "object", "required": ["q"], "properties": {
        "q": {"type": "string", "minLength": 1, "maxLength": 200}}},
    "TvCode": {"type": "object", "required": ["code"], "properties": {
        "code": {"type": "string", "maxLength": 32, "description": "The six digits; spaces are ignored"}}},
    "TorrentFile": {"type": "object", "required": ["torrent"], "properties": {
        "torrent": {"type": "string", "contentEncoding": "base64"}}},
    "LinkStart": {"type": "object", "required": ["url", "request_id"], "properties": {
        "url": {"type": "string", "maxLength": 1500},
        "request_id": {"type": "string", "maxLength": 80},
        "cast_when_ready": {"type": "object", "required": ["target", "batch", "rank"], "properties": {
            "target": {"type": "string", "maxLength": 64}, "batch": {"type": "string", "maxLength": 80},
            "rank": {"type": "integer", "minimum": 0, "maximum": 99}}}}},
    "YouTubeQueue": {"type": "object", "required": ["request_id"], "properties": {
        "url": {"type": "string", "maxLength": 1500},
        "id": {"type": "string"},
        "title": {"type": "string", "maxLength": 120},
        "request_id": {"type": "string", "maxLength": 80}},
        "oneOf": [{"required": ["url"]}, {"required": ["id"]}]},
    "LinkCancel": {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "string"}}},
    "LinkRetry": {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "string"}}},
    "LinkRemove": {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "string"}}},
    "PoolAction": {"type": "object", "required": ["action", "id"], "properties": {
        "action": {"type": "string", "enum": ["ask", "dismiss", "play", "want", "unwant", "remove"]},
        "id": {"type": "string"}}},
    "UploadProbe": {"type": "object", "required": ["key", "size"], "properties": {
        "key": {"type": "string", "pattern": "^qh:[0-9a-f]{32}$"}, "size": {"type": "integer", "minimum": 1}}},
    "UploadStart": {"type": "object", "required": ["name", "size"], "properties": {
        "name": {"type": "string"}, "size": {"type": "integer"}, "queue": {"type": "boolean"},
        "storage_only": {"type": "boolean", "description": "Store without queue or cast; omit queue, cast_target and fingerprint."},
        "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                            "description": "Full file digest required for storage_only."},
        # Browser v3 sampled fingerprint: when the requester's own verified copy
        # is already stored, the host casts/queues it and answers 200
        # {existing: id} instead of 201 with a new upload (#4014).
        "fingerprint": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
        # Seconds read by the browser from the media header: a provisional length
        # for Now Playing until the host's ffprobe confirms it (#4000).
        "duration": {"type": "number", "exclusiveMinimum": 0},
        # Browser-walked MP4 top-level boxes [type, offset, size]; validated, never trusted (#7784).
        "mp4_boxes": {"type": "array", "maxItems": 256, "items": {"type": "array", "minItems": 3, "maxItems": 3}}}},
    "ShareCreate": {"oneOf": [
        {"type": "object", "required": ["upload_id"], "additionalProperties": False, "properties": {
            "upload_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{32}$"}}},
        {"type": "object", "required": ["upload_id", "reselect_id"], "additionalProperties": False, "properties": {
            "upload_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{32}$"},
            "reselect_id": {"type": "string", "pattern": "^[0-9a-f]{20}$"}}},
        {"type": "object", "required": ["not_local", "name", "size", "expected_sha256"],
         "additionalProperties": False,
         "properties": {"not_local": {"const": True},
                        "name": {"type": "string", "minLength": 1, "maxLength": 255},
                        "size": {"type": "integer", "minimum": 1, "maximum": 9007199254740991},
                        "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}}},
        {"type": "object", "required": ["not_local", "name", "size", "expected_sha256", "reselect_id"],
         "additionalProperties": False,
         "properties": {"not_local": {"const": True},
                        "name": {"type": "string", "minLength": 1, "maxLength": 255},
                        "size": {"type": "integer", "minimum": 1, "maximum": 9007199254740991},
                        "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                        "reselect_id": {"type": "string", "pattern": "^[0-9a-f]{20}$"}}},
    ]},
    "SharePull": {"oneOf": [
        {"type": "object", "required": ["share_url"], "additionalProperties": False,
         "properties": {"share_url": {"type": "string", "minLength": 1, "maxLength": 2048}}},
        {"type": "object", "required": ["source_node", "share_token"], "additionalProperties": False,
         "properties": {"source_node": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                        "share_token": {"type": "string", "pattern": "^[A-Za-z0-9_-]{43}$"}}},
    ]},
}


def spec() -> dict:
    return {
        "openapi": "3.1.0",
        "info": {"title": "SmoothCast room API", "version": API_VERSION,
                 "description": "HTTP/SSE API of a SmoothCast node on the trusted home LAN. "
                                "Sessions are cookie-based; mutations also need the CSRF token "
                                "returned by /api/login in X-CSRF-Token."},
        "servers": [{"url": "http://smoothcast.local"}],
        "paths": PATHS,
        "components": {
            "schemas": SCHEMAS,
            "securitySchemes": {
                "session": {"type": "apiKey", "in": "cookie", "name": "sc_portal_session"},
                "csrf": {"type": "apiKey", "in": "header", "name": "X-CSRF-Token"}}},
    }


def dumps() -> str:
    return json.dumps(spec(), indent=2, sort_keys=True) + "\n"
