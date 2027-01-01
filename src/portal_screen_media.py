"""Sends a queue item's film or music to a screen: as it is, or converted by the host while it plays."""
from __future__ import annotations

import portal_local_preview_http
import portal_media
import portal_screens
import portal_server_films
import server_films

STREAM_TIMEOUT = 60.0
_REST = 4.0                 # seconds between two tries to go on with a film whose converter died


def media_headers(handler):
    def write_headers(status: int, headers: dict) -> None:
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name, value)
        handler.send_header("Cache-Control", "private, no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
        handler.send_header("Content-Disposition", "inline")
        handler.send_header("Connection", "close")
        handler.end_headers()
    return write_headers


def prepare_stream(handler) -> None:
    # A paused or buffering browser stops reading; allow it to idle without the
    # short request timeout used for ordinary API calls.
    handler.connection.settimeout(STREAM_TIMEOUT)
    handler.close_connection = True


def _length(handler, path: str) -> float:
    if server_films.parts(path) is not None:
        return portal_media.of_server(handler, path, "length")
    import media_index  # first use: keep it off the start-up import path
    try:
        found = media_index.run_probe(path)
    except (OSError, ValueError, RuntimeError):
        return 0.0
    return found.duration if found is not None else 0.0


def send(handler, item: str, info: dict, query: dict, local: bool, head: bool) -> None:
    path = info["path"]
    suffix = portal_media.safe_suffix(path)
    mode = (query.get("mode") or [""])[0]
    start = 0.0
    try:
        start = float((query.get("start") or ["0"])[0])
    except ValueError:
        raise portal_media.MediaError(400, "Start position is invalid") from None
    if not 0 <= start <= portal_media.MAX_START_SECONDS:
        raise portal_media.MediaError(400, "Start position is out of range")
    kind = portal_screens.media_kind(suffix)
    if kind is None:
        raise portal_media.MediaError(415, "That file type cannot be played on a screen")

    write_headers = media_headers(handler)
    prepare_stream(handler)
    if local:
        portal_local_preview_http.serve(handler, info, query, head=head, write_headers=write_headers)
        return
    with portal_media.stream_slot():
        if mode == "transcode":
            mime = "video/mp4" if kind == "video" else "audio/mp4"
            screens, viewer = handler.server.screens, handler.server._session_key(handler._cookie_token() or "")
            conversion = None if head else screens.converting(viewer, item)
            try:
                broke = portal_media.serve_transcode(handler, path, kind, start, mime, write_headers=write_headers, head=head)
            except portal_media.MediaError:
                if portal_media.of_server(handler, path, "away"):       # it did not even begin
                    screens.broke(conversion, portal_server_films.rest())
                raise
            if broke:
                rest = portal_server_films.rest() if broke == "lost" else _REST
                screens.broke(conversion, rest, _length(handler, path))    # the viewer's connection closes only after this
            return
        mime = portal_screens.direct_mime(suffix)
        if not mime:
            raise portal_media.MediaError(
                415, "This format needs the host to convert it for your screen")
        portal_media.serve_direct(handler, path, mime, head=head,
                                  write_headers=write_headers)
