"""Authenticated local preview descriptors and prepared range delivery."""
from __future__ import annotations

import hmac
import os
from pathlib import Path
import re
import threading

import guest_messages
import portal_media
import portal_screens


class Renditions:
    """Lazy per-server service; direct play never creates conversion storage."""

    def __init__(self, factory=None):
        self._factory = factory
        self._lock = threading.Lock()
        self._service = None
        self._closed = False

    def get(self, *, create=False):
        with self._lock:
            if self._closed:
                return None
            if self._service is None and create:
                if self._factory is None:
                    import paths
                    from portal_local_rendition_admission import RenditionAdmission
                    self._service = RenditionAdmission(paths.cache_dir() / "local-renditions")
                else:
                    self._service = self._factory()
            return self._service

    def close(self):
        with self._lock:
            self._closed = True
            service, self._service = self._service, None
        if service is not None:
            service.close()


def _generation(path):
    handle, size = portal_media.open_regular(path)
    with handle:
        if size <= 0:
            raise portal_media.MediaError(409, "Media is not ready for local preview")
        return portal_media.file_generation(os.fstat(handle.fileno()))


def _valid(query):
    if set(query) - {"preview", "generation", "prepare", "rendition", "retry"}:
        return False
    if query.get("preview") != ["1"]:
        return False
    for key in ("generation", "rendition"):
        if key in query and (len(query[key]) != 1
                or not re.fullmatch(r"[0-9a-f]{64}", query[key][0])):
            return False
    for key in ("prepare", "retry"):
        if key in query and query[key] != ["1"]:
            return False
    if "rendition" in query and ("generation" not in query or "prepare" in query):
        return False
    return "retry" not in query or "prepare" in query


def _prepared(handler, path, kind, query, *, head, write_headers):
    generation = _generation(path)
    if "generation" in query and query["generation"] != [generation]:
        raise portal_media.MediaError(409, "Local preview source changed")
    mime = "video/mp4" if kind == "video" else "audio/mp4"
    if "prepare" in query:
        if head:
            raise portal_media.MediaError(400, "Preparation requires an explicit request")
        # GET media reads use cookie authentication and the existing safe-origin
        # check. Expensive preparation additionally requires the same session's
        # CSRF header; same-origin GET fetch need not include an Origin header.
        expected = handler.server.session_csrf(handler._cookie_token())
        supplied = handler.headers.get("X-CSRF-Token", "")
        if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
            raise portal_media.MediaError(403, "Local preparation requires session confirmation")
        service = handler.server.local_renditions.get(create=True)
        if service is None:
            raise portal_media.MediaError(503, "Local preparation unavailable")
        state = service.request(path, generation, kind, retry="retry" in query)
        if state == "ready":
            with service.lease(path, generation, kind) as hit:
                if hit is not None:
                    handler._send(200, {"ok": True, "generation": generation,
                                        "rendition": hit[1], "mime": mime})
                    return
            state = "busy"
        if state in {"verifying", "pending", "busy"}:
            handler._send(202, {"ok": True, "state": state, "generation": generation})
            return
        if state == "storage":
            # Capacity, not the media: keep the failure actionable and retryable (#5144).
            raise portal_media.MediaError(507, guest_messages.NO_SPACE)
        raise portal_media.MediaError(409 if state == "stale" else 422,
                                      "Could not prepare local media")
    service = handler.server.local_renditions.get()
    if service is None:
        raise portal_media.MediaError(409, "Prepared local media is unavailable")
    with service.lease(path, generation, kind) as hit:
        if hit is None or query["rendition"] != [hit[1]]:
            raise portal_media.MediaError(409, "Prepared local media changed or expired")
        with portal_media.stream_slot():
            portal_media.serve_direct(handler, hit[0], mime, head=head,
                                      expected_generation=hit[1], write_headers=write_headers)


def serve(handler, info, query, *, head, write_headers):
    """Fresh queue resolution by the caller; no client path or digest trust."""
    if not _valid(query):
        raise portal_media.MediaError(400, "Invalid local preview request")
    path = Path(info["path"])
    kind = portal_screens.media_kind(path.suffix)
    if not path.is_absolute() or kind is None:
        raise portal_media.MediaError(415, "This file needs a compatible local preview format")
    if "prepare" in query or "rendition" in query:
        return _prepared(handler, path, kind, query, head=head, write_headers=write_headers)
    mime = portal_screens.direct_mime(path.suffix)
    if not mime:
        raise portal_media.MediaError(415, "This file needs a compatible local preview format")
    if "generation" not in query:
        if head:
            raise portal_media.MediaError(400, "A local preview generation is required")
        handler._send(200, {"ok": True, "generation": _generation(path), "mime": mime})
        return
    with portal_media.stream_slot():
        portal_media.serve_direct(handler, path, mime, head=head,
                                  expected_generation=query["generation"][0],
                                  write_headers=write_headers)
