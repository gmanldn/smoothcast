"""Detached room scrub preview bridge (#2071), with no GTK or client paths.

The control owner publishes a verified local source; HTTP workers only see
the opaque preview token. The POST router enforces the documented room capability.
"""
from __future__ import annotations

import math
from pathlib import Path
import secrets
from threading import Lock

from portal_errors import PortalRequestError
from web_scrub_preview import ScrubPreview, Source


def eligible_source(window, state, *, is_arriving):
    """Select only the owned, complete, probed motion-video source."""
    session = getattr(window, "session", None)
    saved = getattr(session, "state", None)
    media = getattr(window, "media", None)
    generation = state.get("session_id")
    duration = state.get("duration")
    if (getattr(window, "external", True) or not state.get("active")
            or not isinstance(generation, str) or not generation
            or type(duration) not in (int, float) or not math.isfinite(duration)
            or duration <= 0 or saved is None or media is None
            or not getattr(media, "has_video", False)
            or getattr(media, "browser_source", None) is not None):
        return None
    path = getattr(media, "path", None)
    index = getattr(media, "video_stream_index", None)
    if (not isinstance(path, Path) or not path.is_absolute()
            or str(path) != getattr(saved, "file", None)
            or type(index) is not int or index < 0
            or getattr(session, "_growing_input_path", None) is not None
            or is_arriving(path)):
        return None
    return Source(generation, path, float(duration), index)


class PreviewBridge:
    """One lazy cache per room, generation-fenced, no decoder on publish."""

    def __init__(self, start, *, decoder=None, still_lookup=None):
        kwargs = {} if decoder is None else {"decoder": decoder}
        self._cache = ScrubPreview(start, still_lookup=still_lookup, **kwargs)
        self._lock = Lock()
        self._source = None
        self._token = None
        self._allow_decode = False

    def publish(self, source, *, allow_decode):
        with self._lock:
            if source != self._source:
                self._source = source
                self._token = secrets.token_hex(16) if source is not None else None
                self._cache.set_source(source)
            self._allow_decode = bool(allow_decode) and source is not None
            return self._token

    def request(self, token, position, *, exact=False):
        with self._lock:
            if not isinstance(token, str) or token != self._token or self._source is None:
                return None
            return self._cache.request(self._source.session_id, position,
                                       exact=exact, allow_decode=self._allow_decode)

    def servable(self, token, position):
        """True when the position is finite and inside the published source."""
        with self._lock:
            return (isinstance(token, str) and token == self._token
                    and self._source is not None
                    and type(position) in (int, float) and math.isfinite(position)
                    and 0 <= position <= self._source.duration)

    def current(self, token):
        with self._lock:
            return isinstance(token, str) and token == self._token and self._source is not None


def publish_room_source(server, window, state, *, submit, is_arriving):
    """Run on the control owner. Publish only capability and opaque token."""
    source = eligible_source(window, state, is_arriving=is_arriving)
    bridge = getattr(server, "preview_bridge", None)
    if bridge is None and source is not None:
        def start(work):
            if not submit(work, domain="background"):
                raise RuntimeError("preview worker unavailable")
        bridge = server.preview_bridge = PreviewBridge(start)
    token = None
    if bridge is not None:
        token = bridge.publish(source, allow_decode=bool(
            state.get("can_seek") and not state.get("busy")
            and state.get("state") in {"PLAYING", "PAUSED"}))
    state["preview_id"] = token
    state["can_preview"] = token is not None


def route(handler, method, path):
    """POST /api/preview, same-origin room read capability plus CSRF.

    200 JPEG (actual source timestamp header), 202 cache miss, 409 stale.
    Never dispatch into GTK, block on FFmpeg or accept a path from the client.
    """
    if path != "/api/preview":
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
    token = body.get("preview_id")
    position = body.get("position")
    exact = body.get("exact", False)
    if (set(body) - {"preview_id", "position", "exact"}
            or not isinstance(token, str) or len(token) != 32
            or type(position) not in (int, float) or not 0 <= position <= 86400
            or type(exact) is not bool):
        handler._error(400, "Invalid preview request")
        return True
    bridge = getattr(handler.server, "preview_bridge", None)
    if bridge is None or not bridge.current(token):
        handler._error(409, "Playback preview changed")
        return True
    if not bridge.servable(token, position):
        handler._error(400, "Invalid preview request")
        return True
    frame = bridge.request(token, position, exact=exact)
    if not bridge.current(token):
        handler._error(409, "Playback preview changed")
    elif frame is None:
        handler._send(202, {"ok": True, "pending": True})
    else:
        handler._send(200, frame.jpeg, content_type="image/jpeg",
                      extra_headers={"X-Preview-Position": str(frame.position)})
    return True
