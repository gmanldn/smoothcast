"""Scoped Smart Share links for verified storage-only uploads (#7019)."""
from __future__ import annotations

from urllib.parse import quote
import re

import lan_guard
import portal_join
import portal_media
import portal_pool
import portal_screens_http
import portal_uploads
from growing_file import Stalled

_SHARE_PATH = re.compile(r"^/share/([A-Za-z0-9_-]{43})(/qr\.png)?$")
_UPLOAD_ID = re.compile(r"[A-Za-z0-9_-]{32}")


def create(handler, body: dict) -> None:
    """Issue a durable LAN link after the owner-bound storage receipt is committed."""
    server = handler.server
    token = handler._cookie_token() or ""
    ledger = portal_pool.ledger_for(server)
    if ledger is None:
        return handler._error(507, "The share link could not be saved. Retry shortly.")
    if body.get("not_local") is True:
        name, size, digest = body.get("name"), body.get("size"), body.get("expected_sha256")
        try:
            safe_name, _suffix, _audio = portal_uploads._safe_name(name, allow_other=True)
        except portal_uploads.UploadError as exc:
            return handler._error(exc.status, exc.message)
        if (type(size) is not int or not 0 < size <= portal_uploads.MAX_UPLOAD_BYTES
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            return handler._error(400, "The original file identity is incomplete.")
        key = server._session_key(token)
        if not server.session_key_active(key):
            return handler._error(403, "Room access expired.")
        reselect_id = body.get("reselect_id")
        if reselect_id is not None:
            if not isinstance(reselect_id, str) or not re.fullmatch(r"[0-9a-f]{20}", reselect_id):
                return handler._error(400, "The original Not local item is invalid.")
            upload_id = ledger.update_not_local(
                reselect_id, safe_name, size, digest, server.session_participant(token) or "")
            if upload_id is None:
                return handler._error(409, "This Not local item cannot be updated by this participant.")
            _replace_live_source(server, upload_id, key, size)
            return _link_response(handler, ledger, server, upload_id)
        try:
            upload_id = ledger.note_not_local(
                safe_name, size, digest, server.session_display_name(key) or "Someone",
                server.session_participant(token) or "")
        except OSError:
            return handler._error(507, "The Not local entry could not be saved. Retry shortly.")
        _replace_live_source(server, upload_id, key, size)
        return _link_response(handler, ledger, server, upload_id)

    upload_id = body.get("upload_id")
    if not isinstance(upload_id, str) or not _UPLOAD_ID.fullmatch(upload_id):
        return handler._error(400, "Choose a verified file to share.")
    if server.uploads is None:
        return handler._error(503, "File sharing is unavailable.")
    try:
        state = server.uploads.status(token, upload_id)
        if (state.get("storage_only") is not True or state.get("complete") is not True
                or state.get("committed") != state.get("size")
                or state.get("receipt_saved") is not True):
            return handler._error(409, "Wait for the file to finish verifying before sharing it.")
        server.uploads.verified_storage_file(upload_id)
        reselect_id = body.get("reselect_id")
        if reselect_id is not None:
            if not isinstance(reselect_id, str) or not re.fullmatch(r"[0-9a-f]{20}", reselect_id):
                return handler._error(400, "The original Not local item is invalid.")
            source_path, source_name, source_size = server.uploads.verified_storage_file(upload_id)
            source_digest, hashed_size = portal_uploads.media_catalogue.MediaCatalogue.digest_file(source_path)
            if hashed_size != source_size:
                return handler._error(409, "The reselected file changed before it could be shared.")
            fulfilled = ledger.fulfill_not_local(
                reselect_id, upload_id, source_name, source_size, source_digest,
                server.session_participant(token) or "")
            if fulfilled is None:
                return handler._error(409, "This Not local item cannot be updated by this participant.")
            _remove_live_source(server, fulfilled)
            upload_id = fulfilled
        bearer = ledger.share_token(upload_id)
        base = portal_screens_http._room_url(server)
        if not portal_join.is_join_url(base):
            return handler._error(503, "A LAN share address is not available on this network.")
        url = base.rstrip("/") + "/share/" + bearer
        qr = base.rstrip("/") + "/share/" + bearer + "/qr.png"
    except portal_uploads.UploadError as exc:
        return handler._error(exc.status, exc.message)
    except OSError:
        return handler._error(507, "The share link could not be saved. Retry shortly.")
    handler._send(200, {"ok": True, "url": url, "qr_url": qr, "state": "ready"})


def pull_start(handler, body: dict) -> None:
    import mesh_share_app_transfer
    service = getattr(handler.server, "mesh_share_node", None)
    if service is None:
        return handler._error(503, "Mesh share transfers are unavailable on this computer.")
    try:
        if isinstance(body.get("share_url"), str):
            result = service.start_pull_url(body["share_url"])
        else:
            node, token = body.get("source_node"), body.get("share_token")
            if (not isinstance(node, str) or re.fullmatch(r"[0-9a-f]{32}", node) is None
                    or not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None):
                return handler._error(400, "Choose a valid LAN share and source computer.")
            result = service.start_pull(node, token)
    except mesh_share_app_transfer.ShareRefused as exc:
        return handler._error(503, f"{exc}.")
    except ConnectionError:  # its text is written for the log, not for a person
        return handler._error(409, "The source computer did not answer. Check that it is on, then retry.")
    except (ValueError, portal_uploads.UploadError) as exc:
        return handler._error(409, f"{str(exc).rstrip('.')}.")
    handler._send(202, {"ok": True, **result})


def pull_status(handler, path: str) -> bool:
    if not handler._authorized(path, "GET") or handler._throttle("read"):
        return True
    match = re.fullmatch(r"/api/share/pull/([0-9a-f]{24})", path)
    if match is None:
        handler._error(404, "That peer transfer is no longer available.")
        return True
    service = getattr(handler.server, "mesh_share_node", None)
    result = service.pull_status(match.group(1)) if service is not None else None
    if result is None:
        handler._error(404, "That peer transfer is no longer available.")
    else:
        handler._send(200, {"ok": True, **result})
    return True


def pull_pause(handler, path: str) -> bool:
    if not handler._authorized(path, "POST") or handler._throttle("mutation"):
        return True
    match = re.fullmatch(r"/api/share/pull/([0-9a-f]{24})/pause", path)
    if match is None:
        handler._error(404, "That peer transfer is no longer available.")
        return True
    service = getattr(handler.server, "mesh_share_node", None)
    paused = service.pause_pull(match.group(1)) if service is not None else False
    if not paused:
        handler._error(409, "This peer transfer is no longer receiving.")
    else:
        handler._send(200, {"ok": True, "state": "pausing"})
    return True


def _link_response(handler, ledger, server, upload_id: str) -> None:
    try:
        bearer = ledger.share_token(upload_id)
        entry = next((row for row in ledger.entries() if row["upload_id"] == upload_id), None)
        if entry is None:
            return handler._error(404, "The share entry is no longer available.")
        source = getattr(server, "_smart_share_sources", {}).get(upload_id)
        if entry["state"] == "not_local" and source is None:
            return handler._error(503, "The original file source could not be registered. Reopen Smart Share and reselect the file.")
        base = portal_screens_http._room_url(server)
        if not portal_join.is_join_url(base):
            return handler._error(503, "A LAN share address is not available on this network.")
        root = base.rstrip("/") + "/share/" + bearer
    except OSError:
        return handler._error(507, "The share link could not be saved. Retry shortly.")
    handler._send(201, {"ok": True, "url": root, "qr_url": root + "/qr.png",
                        "state": entry["state"],
                        **({"source_id": source[1]} if entry["state"] == "not_local" else {})})


def _replace_live_source(server, upload_id: str, owner_key: str, size: int) -> str | None:
    registry = getattr(server, "browser_ranges", None)
    if registry is None:
        return None
    sources = getattr(server, "_smart_share_sources", None)
    old = sources.get(upload_id) if sources is not None else None
    if old is not None:
        registry.remove(old[1])
        sources.pop(upload_id, None)
    try:
        session = registry.create(owner_key, size)
    except (Stalled, ValueError):
        return None
    if sources is None:
        sources = server._smart_share_sources = {}
    sources[upload_id] = (owner_key, session.id)
    return session.id


def _remove_live_source(server, upload_id: str) -> None:
    sources = getattr(server, "_smart_share_sources", {})
    old = sources.pop(upload_id, None)
    registry = getattr(server, "browser_ranges", None)
    if old is not None and registry is not None:
        registry.remove(old[1])


def route(handler, method: str, path: str) -> bool:
    """Serve the bearer link or its QR. Data is bounded and only the file is public."""
    import portal_share_files
    if method != "GET":
        return False
    match = _SHARE_PATH.fullmatch(path)
    if match is None:
        if not path.startswith("/share/"):
            return False
        handler._error(404, "This share link is no longer available.")  # never no reply (#9436)
        return True
    if not lan_guard.is_lan_address(handler.client_address[0]):
        handler._error(403, "Share links are available on the home network only.")
        return True
    bearer, qr_suffix = match.groups()
    server = handler.server
    ledger = portal_pool.ledger_for(server)
    upload_id = ledger.resolve_share(bearer) if ledger is not None else None
    if upload_id is None or server.uploads is None:
        handler._error(404, "This share link is no longer available.")
        return True
    entry = next((row for row in ledger.entries() if row["upload_id"] == upload_id), None)
    if entry is None or entry.get("storage_only") is not True:
        handler._error(404, "This share link is no longer available.")
        return True
    base = portal_screens_http._room_url(server)
    url = base.rstrip("/") + "/share/" + bearer
    if qr_suffix:
        try:
            png = portal_join.qr_png(url)
        except (ImportError, ValueError):
            handler._error(503, "Share QR is unavailable on this computer.")
        else:
            handler._send(200, png, content_type="image/png",
                          extra_headers={"Cache-Control": "no-store",
                                         "X-Content-Type-Options": "nosniff"})
        return True
    if entry["state"] == "not_local":
        source = getattr(server, "mesh_share_node", None)
        ticket = (source.browser_ticket(upload_id, bearer, handler.client_address[0])
                  if source is not None else None)
        if ticket is None:
            handler._error(503, "The original file source is offline. Ask its owner to reopen Smart Share or reselect it.")
            return True
        target = (f"http://{source.bind_ip}:{ticket['port']}/acq/"
                  f"{ticket['job']}/{ticket['token']}")
        handler.send_response(302)
        handler.send_header("Location", target)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        handler.end_headers()
        return True
    try:
        stored_id = entry.get("storage_upload_id") or upload_id
        # Resolve the local upload receipt or a SHA-verified direct peer pull.
        source_entry = dict(entry, storage_upload_id=stored_id)
        path_on_disk, name, size = portal_share_files.verified(server, source_entry)
    except portal_uploads.UploadError as exc:
        handler._error(exc.status, exc.message)
        return True

    def write_headers(status: int, headers: dict) -> None:
        handler.send_response(status)
        for key, value in headers.items():
            handler.send_header(key, value)
        handler.send_header("Content-Disposition", "attachment; filename=\"download.bin\"; filename*=UTF-8''"
                            + quote(name, safe=""))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        handler.end_headers()

    try:
        with portal_media.stream_slot():
            portal_media.serve_direct(handler, path_on_disk, "application/octet-stream",
                                      head=method == "HEAD", write_headers=write_headers)
    except portal_media.MediaError as exc:
        handler._error(exc.status, exc.message)
    return True
