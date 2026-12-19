"""``GET /api/survey``: the room's passive site survey, redacted by role (#710). GTK-free.

Reads only what discovery already holds (mesh view, DNS-SD peers, the receiver catalogue
the daemon scanned). Nothing here opens a socket. The host sees addresses and every
category; a guest sees the safe subset (see ``room_survey.redact``).
"""
from __future__ import annotations

import time

import room_survey

PATH = "/api/survey"


def _mesh(server) -> tuple[str, list]:
    feed = getattr(server, "mesh_feed", None)
    if feed is None:
        return "", []
    try:
        view = feed._publisher.view
        return str(view.local_id), list(view.nodes)
    except (AttributeError, TypeError):
        return "", []


def load(server) -> tuple[dict, dict]:
    local_id, nodes = _mesh(server)
    mesh_on = getattr(server, "mesh_feed", None) is not None
    directory = getattr(server, "peer_directory", None)
    source = getattr(server, "survey_receivers", None)
    peers = directory.snapshot() if directory is not None else None
    receivers = None
    if callable(source):
        try:
            receivers = source()
        except Exception:  # noqa: BLE001 - a discovery fault is reported as unavailable
            receivers = None
    sweeper = getattr(server, "survey_sweeper", None)
    swept = sweeper.results() if sweeper is not None and sweeper.enabled else None
    entries, states = room_survey.collect(
        local_id=local_id, peers=peers, mesh_nodes=nodes if mesh_on else None, receivers=receivers,
        swept=swept)
    states["scan"]["supported"] = sweeper is not None
    for extra in room_survey.mesh_targets(nodes, local_id) if mesh_on else ():
        entries.setdefault(extra["key"], extra)
    return entries, states


def document(server, *, host: bool) -> dict:
    survey = getattr(server, "room_survey", None)
    if survey is None:
        survey = server.room_survey = room_survey.Survey(time.monotonic)
    return room_survey.redact(survey.snapshot(lambda: load(server)), host=host)


def get(handler, path: str) -> bool:
    if path != PATH:
        return False
    host = handler.server.session_is_host(handler._cookie_token())
    handler._send(200, document(handler.server, host=host))
    return True


def post(handler, body: dict) -> None:
    """``POST /api/survey``: the host turns the light network look on or off."""
    server = handler.server
    if not server.session_is_host(handler._cookie_token()):
        return handler._error(403, "Only the host computer can change network scanning")
    value = body.get("scan")
    if not isinstance(value, bool):
        return handler._error(400, "Say whether scanning should be on or off.")
    sweeper = getattr(server, "survey_sweeper", None)
    if sweeper is None:
        return handler._error(503, "Network scanning is not available on this computer")
    sweeper.set_enabled(value)
    save = getattr(server, "survey_prefs_save", None)
    if callable(save):
        save(value)
    server.room_survey = None  # rebuild at once so the page reflects the change
    handler._send(200, {"ok": True, "scan": value})
