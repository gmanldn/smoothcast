"""Authenticated HTTP rendezvous for internally registered browser media sources."""
from __future__ import annotations

import re

from browser_range_source import BLOCK_BYTES
from growing_file import Cancelled

_TOKEN = r"[A-Za-z0-9_-]{32}"
_ROUTE = re.compile(rf"/api/browser-source/({_TOKEN})/(poll|{_TOKEN})")


def route(handler, method: str, path: str) -> bool:
    match = _ROUTE.fullmatch(path)
    if match is None:
        return False
    source_id, operation = match.groups()
    poll = method == "GET" and operation == "poll"
    reply = method == "PUT" and operation != "poll"
    if not (poll or reply):
        handler._error(405, "Method not allowed")
        return True
    template = ("/api/browser-source/{id}/poll" if poll
                else "/api/browser-source/{id}/{request}")
    if reply and not handler._client_compatible():
        return True
    if not handler._authorized(template, method, csrf=reply):
        return True
    if handler._throttle("upload"):
        return True
    server = handler.server
    owner = server._session_key(handler._cookie_token() or "")
    session = server.browser_ranges.get(owner, source_id)
    if session is None:
        handler._error(404, "Browser source unavailable")
        return True
    try:
        request = session.poll(owner)
    except Cancelled:
        handler._error(404, "Browser source unavailable")
        return True
    if poll:
        handler._send(200, {"ok": True, "request": request})
        return True
    if request is None or request["id"] != operation:
        handler._error(409, "Range request expired or already answered")
        return True
    raw_length = handler.headers.get("Content-Length", "")
    if (handler.headers.get("Transfer-Encoding")
            or not re.fullmatch(r"[0-9]{1,6}", raw_length)):
        handler._error(400, "Invalid range reply length")
        return True
    length = int(raw_length)
    if not 0 < length <= BLOCK_BYTES or length != request["length"]:
        handler._error(400, "Range reply length does not match")
        return True
    try:
        data = handler.rfile.read(length)
    except OSError:
        handler._error(400, "Incomplete range reply")
        return True
    if len(data) != length:
        handler._error(400, "Incomplete range reply")
    elif not server.session_key_active(owner):
        handler._error(403, "Session expired")
    elif not session.reply(owner, operation, data):
        handler._error(409, "Range request expired or already answered")
    else:
        handler._send(200, {"ok": True})
    return True
