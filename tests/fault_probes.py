"""One well-formed request per route, and the call that route depends on (#9436).

``PROBES`` is the list of routes whose dependency fault is proved to happen: the sweep
replaces ``on`` with a call that raises, sends ``body`` to ``path``, and requires that the
raising call was made. A route that is not listed has a result, but not that proof.
"""
from __future__ import annotations

import base64
from contextlib import ExitStack
from dataclasses import dataclass, field
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch


@dataclass(frozen=True)
class Probe:
    # ``name`` on the portal server, ``part.method`` of something attached to it, or ``module:name``.
    on: str = "dispatch"
    body: dict = field(default_factory=dict)
    path: str = ""
    signed_in: bool = True
    attached: dict = field(default_factory=dict)  # server parts the host wires up and PortalRig does not
    beside: dict = field(default_factory=dict)  # other methods the same part needs to answer first
    # The room carries on without this part, so the reply is a 200 that must hold this text...
    still: str = ""
    # ...or a live stream, which has already started: the phone reports one that stops with no end event.
    cut_short: bool = False


JOB = "0" * 24
REQUEST = {"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "request_id": "sweep-1"}
UPLOAD = "/api/uploads/" + "0" * 32
SCREEN = "/api/screens/abcdef01"

MEDIA_KEY = "qh:" + "0" * 32
MESH = {"mesh_feed": SimpleNamespace(_publisher=SimpleNamespace(view=SimpleNamespace(local_id="a", nodes=["a"])))}

MATCH = (None, [{"title": "Metropolis", "_art_token": "0" * 32}], "Metropolis", 0, float("inf"))


class _AnySession(dict):
    """The search results every session is holding."""

    def get(self, _key, _default=None):
        return MATCH


PROBES: dict[str, Probe] = {
    "POST /api/subtitles/open": Probe(body={"name": "a.srt", "expected_session_id": "a", "data": base64.b64encode(
        b"1\n00:00:01,000 --> 00:00:02,000\nHello\n").decode()}),
    # Playback state and the receiver.
    "GET /api/events": Probe(),
    "GET /api/status": Probe(),
    "GET /api/media/": Probe(),
    "POST /api/receivers": Probe(),
    "POST /api/sender/bind": Probe(),
    "POST /api/sender/release": Probe(),
    "POST /api/sender/report": Probe(),
    "POST /api/external/forget": Probe(),
    "POST /api/external/identify": Probe(body={"query": "Metropolis"}),
    "POST /api/external/confirm": Probe(body={"choice": 0}, attached={
        "external_candidates": _AnySession(), "external_matches": SimpleNamespace(generation=lambda: 0)}),
    # Queue and downloads. Every action has its own sweep; this is the route they share.
    "POST /api/action": Probe(body={"action": "stop"}),
    "POST /api/link-jobs": Probe("link_jobs.submit", REQUEST),
    "POST /api/link-jobs/cancel": Probe("link_jobs.cancel", {"id": JOB}),
    "POST /api/link-jobs/retry": Probe("link_jobs.retry", {"id": JOB}),
    "POST /api/link-jobs/remove": Probe("link_jobs.remove_failed", {"id": JOB}),
    "POST /api/link-jobs/inspect": Probe("torrent_intake:inspect_file", {"torrent": ""}),
    "POST /api/link-jobs/playback": Probe(body=REQUEST, attached={"youtube_queue_enabled": lambda: True}),
    "GET /api/link-jobs/watch": Probe(path="/api/link-jobs/watch?queue_id=" + "0" * 12),
    "GET /api/link-jobs/thumbnail": Probe(
        "youtube_queue_image", path=f"/api/link-jobs/thumbnail?id={'0' * 12}&v={'0' * 16}"),
    # Uploads and sharing.
    "POST /api/uploads/target": Probe(),
    "POST /api/uploads": Probe("uploads.create", {"name": "film.mp4", "size": 1}),
    "POST /api/uploads/announce": Probe("uploads.announce", {"files": [{"name": "film.mp4", "size": 1}]}),
    "POST /api/uploads/probe": Probe("upload_probe:for_server", {"key": "0" * 64, "size": 1}),
    "POST /api/uploads/": Probe("uploads.finalize", path=UPLOAD + "/complete",
                                beside={"is_queue_only": lambda *_: True}),
    "PUT /api/uploads/": Probe("uploads.append", path=UPLOAD),
    "DELETE /api/uploads/": Probe("uploads.cancel", path=UPLOAD),
    "POST /api/share": Probe("uploads.status", {"upload_id": "0" * 32}, attached={"share_ledger": object()}),
    "POST /api/share/pull": Probe("mesh_share_node.start_pull_url", {"share_url": "http://192.168.1.2:8000/share/x"}),
    "POST /api/share/pull/": Probe("mesh_share_node.pause_pull", path=f"/api/share/pull/{JOB}/pause"),
    "GET /api/share/pull/": Probe("mesh_share_node.pull_status", path=f"/api/share/pull/{JOB}"),
    "GET /api/browser-source/": Probe("browser_ranges.get", path=f"/api/browser-source/{'a' * 32}/poll"),
    "PUT /api/browser-source/": Probe("browser_ranges.get", path=f"/api/browser-source/{'a' * 32}/{'b' * 32}"),
    # Settings.
    "GET /api/settings": Probe(),
    "GET /api/settings/shared": Probe(),
    "POST /api/settings": Probe(body={"key": "quality", "value": "balanced"}),
    "GET /api/settings/magnets": Probe("magnet_sources:settings_snapshot"),
    "POST /api/settings/magnets": Probe("magnet_sources:save_settings"),
    "GET /api/find/links": Probe("magnet_sources:shared_snapshot"),
    "POST /api/settings/tmdb": Probe("find_watch:WatchService.set_key", {"key": "0" * 32}),
    "POST /api/import": Probe("importers:run_upload", {"source": "kodi", "data": "e30="}),
    "GET /api/export": Probe("exporters:local_bundle"),
    "POST /api/mix-projects": Probe("mix_projects:MixProjects.create", {"op": "create", "name": "Evening", "media": []}),
    "POST /api/survey": Probe("survey_sweeper.set_enabled", {"scan": True}),
    "POST /api/update": Probe("update_runner.apply", {"confirmed": True}),
    # Room access.
    "GET /api/session": Probe("resume_session"),
    "POST /api/login": Probe("login", {"pin": "000000", "name": "Guest"}, signed_in=False),
    "POST /api/launch-tab/release": Probe("browser_single_open:release", {"token": "0" * 32}),
    "POST /api/profile": Probe("room.rename", {"name": "Sam"}),
    "POST /api/room/rename": Probe(body={"name": "Lounge"}),
    "POST /api/room/access": Probe("store:replace_bytes", {"op": "lock"}),
    # Screens.
    "GET /api/screens": Probe("screens.snapshot"),
    "POST /api/screens": Probe("screens.register", {"name": "Kitchen", "capabilities": {}}),
    "GET /api/screens/": Probe("screens.snapshot", path=SCREEN),
    "POST /api/screens/": Probe("screens.command", {"action": "pause", "command_id": "sweep-1"},
                                path=SCREEN + "/command"),
    "DELETE /api/screens/": Probe("screens.remove", path=SCREEN),
    # Library, search and the media pool.
    "GET /api/libraries": Probe("library_browser.libraries"),
    "GET /api/libraries/": Probe("library_browser.browse", path="/api/libraries/node/folder"),
    "GET /api/search": Probe("library_search", path="/api/search?q=film"),
    "POST /api/search/magnets": Probe("link_readiness_provider.search_magnets", {"q": "some film"}),
    "POST /api/search/magnets/stream": Probe(
        "link_readiness_provider.search_magnets", {"q": "some film"}, cut_short=True),
    "GET /api/search/stream": Probe("library_search_stream", path="/api/search/stream?q=film", cut_short=True),
    "POST /api/find/suggest": Probe("library_search", {"q": "film"}, still='"suggestions": []'),
    "POST /api/find/watch": Probe("find_watch.configured", {"q": "Metropolis", "kind": "film"}),
    "POST /api/servers/films": Probe("media_servers:MediaServers.films"),
    "POST /api/servers/players": Probe("media_servers:MediaServers.players", {"server": "a"}),
    "POST /api/servers/play": Probe("media_servers:MediaServers.play", {"server": "a", "player": "b", "film": "c"}),
    "POST /api/servers/progress": Probe("server_film_play:Films.watch", {"item": "a", "play": 1, "state": "playing", "position": 1}),
    "POST /api/servers/queue": Probe("media_servers:MediaServers.copy", {"server": "a", "film": "c"}),
    "POST /api/settings/servers": Probe("media_servers:MediaServers.for_host"),
    "GET /api/settings/tmdb": Probe("find_watch.configured", still='"configured": false'),
    "GET /api/external/artwork": Probe(
        path="/api/external/artwork?token=" + "0" * 32, attached={"external_candidates": _AnySession()}),
    "GET /share/": Probe("share_ledger.resolve_share", path="/share/" + "A" * 43),
    "GET /nodes": Probe("nodes_provider", still="</html>"),
    "GET /api/mesh/heartbeat": Probe("mesh_heartbeat", still='"heartbeat": null', attached=MESH),
    "POST /api/search/youtube": Probe("link_readiness_provider.search_youtube", {"q": "film"}),
    "POST /api/find/playlist": Probe("library_browser.playlist", {"text": "#EXTM3U\na.mp4", "name": "a.m3u"}),
    "GET /api/pool": Probe("share_ledger.entries", attached={"uploads": SimpleNamespace(root=".", sweep_stale_soon=lambda: None)}),
    "POST /api/pool": Probe("share_ledger.ask", {"action": "ask", "id": "abc"}),
    "GET /api/network": Probe("network_sampler.sample"),
    "GET /api/mesh": Probe("mesh_feed.snapshot"),
    "GET /api/mesh/events": Probe("mesh_feed.open"),
    "GET /api/mesh/profiles": Probe("node_profile:redact", attached=MESH),
    "GET /api/mesh/diagram.svg": Probe("node_profile:redact", attached=MESH),
    "GET /api/survey": Probe("peer_directory.snapshot", attached={"room_survey": None}),
    "GET /api/flows": Probe("portal_flows:document"),
    "GET /api/update": Probe("update_runner.snapshot"),
    "GET /mesh/library/": Probe("library_replication.handle"),
    "GET /mesh/file/": Probe("mesh_files.serve", path="/mesh/file/" + MEDIA_KEY),
    "GET /mesh/subtitles/": Probe("mesh_subtitles.answer", path="/mesh/subtitles/" + MEDIA_KEY),
    "POST /api/cover": Probe("cover_bridge.current", {"cover_id": "0" * 32}),
    "POST /api/preview": Probe("preview_bridge.current", {"preview_id": "0" * 32, "position": 0}),
}

# Further state changes behind a route already listed: each must meet its own fault too.
MORE: dict[str, tuple[Probe, ...]] = {
    "POST /api/room/access": (Probe("revoke_all", {"op": "sign_out_all", "confirmed": True}),
                              Probe("revoke_participant", {"op": "remove", "participant_id": "someone"})),
    "POST /api/settings/magnets": (
        Probe("link_readiness_provider.addon_manifest",
              {"addon": {"action": "install", "url": "https://addon.example/manifest.json"}}),),
}

# These answer from memory or from constant bytes: there is no call that could fail.
NOTHING_TO_FAIL = frozenset({
    "GET /", "GET /index.html", "GET /api/openapi.json", "GET /silence.wav", "GET /api/config",
    "GET /screen", "GET /donate", "GET /companion", "GET /companion/smoothcast-companion.zip",
    "GET /api/sender/session",
})


def install(server, probe: Probe, fail) -> ExitStack:
    """Make *probe*'s dependency raise until the returned context closes."""
    undo = ExitStack()

    def swap(owner, name, value):
        undo.enter_context(patch.object(owner, name, value, create=owner is server))

    for name, value in probe.attached.items():
        swap(server, name, value)
    module, _, inside = probe.on.partition(":")
    part, _, method = (inside or module).rpartition(".")
    if inside:
        owner = import_module(module)
        swap(getattr(owner, part) if part else owner, method, fail)
    elif part and getattr(server, part, None) is None:
        # Every request asks the upload store to start its hourly sweep.
        swap(server, part, SimpleNamespace(sweep_stale_soon=lambda: None, **probe.beside, **{method: fail}))
    else:
        swap(getattr(server, part) if part else server, method, fail)
    return undo
