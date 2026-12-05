"""POST /api/cover route (#3254), split from ``portal_cover`` (re-exported there)."""
from __future__ import annotations

from portal_errors import PortalRequestError


def route(handler, method, path) -> bool:
    """POST /api/cover: 200 image, 202 still looking, 404 no art, 409 media changed."""
    if path != "/api/cover":
        return False
    if method != "POST":
        handler._error(405, "Method not allowed")
        return True
    if not handler._client_compatible():
        return True
    if not handler._authorized(path, method, csrf=True) or handler._throttle("read"):
        return True
    try:
        body = handler._body()
    except PortalRequestError as exc:
        handler._exception_error(exc)
        return True
    token = body.get("cover_id")
    if set(body) - {"cover_id"} or not isinstance(token, str) or len(token) != 32:
        handler._error(400, "Invalid cover request")
        return True
    bridge = getattr(handler.server, "cover_bridge", None)
    if bridge is None or not bridge.current(token):
        handler._error(409, "Playback changed")
        return True
    found = bridge.request(token)
    if not bridge.current(token):
        handler._error(409, "Playback changed")
    elif found is None:
        handler._send(202, {"ok": True, "pending": True})
    elif found is False:
        handler._error(404, "No cover art")
    else:
        handler._send(200, found.data, content_type=found.mime)
    return True
