"""Peer-replication, mesh-media and library-browse routes split out of portal.py (#689).

Each function takes the live ``_Handler`` and behaves exactly as the former method did.
"""
from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

import portal_media


def mesh_library(handler, path: str) -> None:
    """Replication pages for peers (docs/MESH_SEARCH.md section 2, #410)."""
    import library_replication
    replication = getattr(handler.server, "library_replication", None)
    if replication is None:
        return handler._error(404, "Library sharing is not enabled")
    params = {k: v[0] for k, v in parse_qs(urlsplit(handler.path).query).items()}
    status, payload, extra = replication.handle(path, params, handler.client_address[0])
    if status >= 400:
        return handler._send(status, {"ok": False, **payload}, extra_headers=extra)
    body, headers = library_replication.encode(
        payload, "gzip" in handler.headers.get("Accept-Encoding", ""))
    return handler._send(status, body, extra_headers={**extra, **headers})


def mesh_file(handler, path: str, *, head: bool) -> None:
    """Ranged media bytes by content key, served locally or proxied (#422)."""
    import mesh_files
    files = getattr(handler.server, "mesh_files", None)
    key = mesh_files.key_from_path(path)
    if files is None or key is None:
        return handler._error(404, "That media is not available right now")

    def write_headers(status: int, headers: dict) -> None:
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name, value)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()

    try:
        files.serve(handler, key, head=head, write_headers=write_headers)
    except portal_media.MediaError as exc:
        return handler._exception_error(exc)
    handler.close_connection = True


def mesh_subtitles(handler, path: str) -> None:
    """The subtitle files beside a shared film, for the mesh's own computers (#10756)."""
    shared = getattr(handler.server, "mesh_subtitles", None)
    status, body = (404, b"") if shared is None else shared.answer(path, handler.client_address[0])
    if status != 200:
        return handler._error(status, "Those subtitles are not available right now.", code="subtitle.unavailable")
    return handler._send(200, body, **({"content_type": "application/octet-stream"} if isinstance(body, bytes) else {}))


def libraries(handler) -> None:
    """Libraries on the network: nodes and their shared folders, browsable by path (#413)."""
    if not handler._authorized(handler.path, "GET"):
        return
    if urlsplit(handler.path).path == "/api/libraries/servers/poster":     # needs no shared folder (#493)
        import portal_media_servers
        return None if handler._throttle("read") else portal_media_servers.poster(handler)
    browser = getattr(handler.server, "library_browser", None)
    if browser is None:
        return handler._send(200, {"origins": []})
    parts = urlsplit(handler.path)
    rest = parts.path[len("/api/libraries"):].strip("/")
    if not rest:
        return handler._send(200, browser.libraries())
    if rest == "recent":
        return handler._send(200, browser.recent())
    origin, _, folder = rest.partition("/")
    query = parse_qs(parts.query)
    try:
        result = browser.browse(unquote(origin), unquote(folder),
                                (query.get("path") or [""])[0],
                                (query.get("cursor") or [None])[0])
    except ValueError:
        return handler._error(400, "That folder path is not valid.")
    if result is None:
        return handler._error(404, "That library isn't available right now.")
    return handler._send(200, result)
