"""Authenticated local preview descriptors and prepared range delivery."""
from __future__ import annotations

import hmac
import os
from pathlib import Path
import re
import threading

import guest_messages
import portal_local_progressive
import portal_media
import portal_screens
import server_films


def _default_root() -> Path:
    import paths
    return paths.cache_dir() / "local-renditions"


class Renditions:
    """Lazy per-server service; direct play never creates conversion storage."""

    def __init__(self, factory=None):
        self._factory = factory
        self._lock = threading.Lock()
        self._service = None
        self._subtitles = None
        self._closed = False

    def subtitles(self):
        """What the films' own subtitles say; ``None`` once the room is closing."""
        with self._lock:
            if self._subtitles is None and not self._closed:
                from film_subtitles import FilmSubtitles  # first use: keep it off the start-up import path
                self._subtitles = FilmSubtitles()
            return self._subtitles

    def get(self, *, create=False):
        with self._lock:
            if self._closed:
                return None
            if self._service is None and create:
                if self._factory is None:
                    from portal_local_rendition_admission import RenditionAdmission
                    self._service = RenditionAdmission(_default_root())
                else:
                    self._service = self._factory()
            return self._service

    def offer(self, path, key):
        """Verified identity of rendition *key* for the shared file at *path*, or ``None``.

        For the mesh entry route (#5065): never starts the service or any work.
        """
        service = self.get()
        try:
            return None if service is None else service.offer(path, _generation(path), key)
        except (OSError, ValueError, portal_media.MediaError):
            return None

    def forget(self, sources):
        """Remove the outputs that serve only these deleted files; False while any is owed (#10559).

        Outputs outlive a restart, so the service is loaded when an earlier run left some.
        """
        service = self.get(create=self._factory is not None or _default_root().is_dir())
        if service is None:
            return not self._closed
        return service.forget(sources)

    def close(self):
        with self._lock:
            self._closed = True
            service, self._service = self._service, None
            subtitles, self._subtitles = self._subtitles, None
        if subtitles is not None:
            subtitles.close()
        if service is not None:
            service.close()


class Progressive:
    """Server-owned map of source generation to ``(Publication, SegmentStore)``.

    The trusted publisher registers; requests only look up by a generation the
    caller has already re-verified against the live source (#5032).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}

    def register(self, publication, store):
        with self._lock:
            self._entries[publication.generation] = (publication, store)

    def get(self, generation):
        with self._lock:
            return self._entries.get(generation)

    def discard(self, generation):
        with self._lock:
            return self._entries.pop(generation, None)


def _generation(path):
    handle, size = portal_media.open_regular(path)
    with handle:
        if size <= 0:
            raise portal_media.MediaError(409, "Media is not ready for local preview")
        return portal_media.file_generation(os.fstat(handle.fileno()))


MAX_TRACK_INDEX = 65535
_ALLOWED_KEYS = {"preview", "generation", "prepare", "rendition", "retry", "tracks", "audio",
                 "progressive"}
_PROGRESSIVE_NAME = re.compile(r"playlist\.m3u8|init\.mp4|(?:0|[1-9][0-9]{0,4})\.m4s")


def _valid(query):
    if set(query) - _ALLOWED_KEYS:
        return False
    if query.get("preview") != ["1"]:
        return False
    if "progressive" in query:
        return (set(query) == {"preview", "generation", "progressive"}
                and len(query["progressive"]) == 1
                and _PROGRESSIVE_NAME.fullmatch(query["progressive"][0]) is not None
                and len(query["generation"]) == 1
                and re.fullmatch(r"[0-9a-f]{64}", query["generation"][0]) is not None)
    for key in ("generation", "rendition"):
        if key in query and (len(query[key]) != 1
                or not re.fullmatch(r"[0-9a-f]{64}", query[key][0])):
            return False
    for key in ("prepare", "retry", "tracks"):
        if key in query and query[key] != ["1"]:
            return False
    if "audio" in query and (len(query["audio"]) != 1
            or not re.fullmatch(r"[0-9]{1,5}", query["audio"][0])
            or int(query["audio"][0]) > MAX_TRACK_INDEX):
        return False
    if "rendition" in query and ("generation" not in query or "prepare" in query):
        return False
    if "tracks" in query and (set(query) & {"prepare", "rendition", "retry", "audio"}
                              or "generation" not in query):
        return False
    if "audio" in query and not ({"prepare", "rendition"} & set(query)):
        return False
    return "retry" not in query or "prepare" in query


def _audio_index(query):
    values = query.get("audio")
    return int(values[0]) if values else None


def _confirmed(handler):
    """Expensive local work needs the same session's CSRF confirmation.

    GET media reads use cookie authentication and the existing safe-origin
    check; requesting a soundtrack list or a conversion additionally requires
    the session's own token.
    """
    expected = handler.server.session_csrf(handler._cookie_token())
    supplied = handler.headers.get("X-CSRF-Token", "")
    return bool(expected) and hmac.compare_digest(expected.encode(), supplied.encode())


def _delivery(hit):
    """Product-facing path of the leased output (#5153): observed, never planned.

    A lease that cannot say how its output was produced is reported as Unknown.
    """
    import delivery_path
    summary = delivery_path.summarize_delivery({"mode": getattr(hit, "mode", None)})
    return {"chip": summary.chip, "reason": summary.reason}


def _prepared(handler, path, kind, query, *, head, write_headers):
    generation = _generation(path)
    if "generation" in query and query["generation"] != [generation]:
        raise portal_media.MediaError(409, "Local preview source changed")
    mime = "video/mp4" if kind == "video" else "audio/mp4"
    audio = _audio_index(query)
    if "prepare" in query:
        if head:
            raise portal_media.MediaError(400, "Preparation requires an explicit request")
        if not _confirmed(handler):
            raise portal_media.MediaError(403, "Local preparation requires session confirmation")
        service = handler.server.local_renditions.get(create=True)
        if service is None:
            raise portal_media.MediaError(503, "Local preparation unavailable")
        state = service.request(path, generation, kind, retry="retry" in query, audio=audio)
        if state == "ready":
            with service.lease(path, generation, kind, audio=audio) as hit:
                if hit is not None:
                    payload = {"ok": True, "generation": generation,
                               "rendition": hit[1], "mime": mime,
                               "delivery": _delivery(hit)}
                    if audio is not None:
                        payload["audio"] = audio
                    handler._send(200, payload)
                    return
            state = "busy"
        if state == "unsupported":
            # Capacity is never invented: the refused soundtrack is explained.
            raise portal_media.MediaError(
                422, service.refusal(path, generation, kind)
                or "That soundtrack cannot play on this device.")
        if state in {"verifying", "pending", "busy"}:
            payload = {"ok": True, "state": state, "generation": generation}
            if audio is not None:
                payload["audio"] = audio
            handler._send(202, payload)
            return
        if state == "storage":
            # Capacity, not the media: keep the failure actionable and retryable (#5144).
            raise portal_media.MediaError(507, guest_messages.NO_SPACE)
        raise portal_media.MediaError(409 if state == "stale" else 422,
                                      "Could not prepare local media")
    service = handler.server.local_renditions.get()
    if service is None:
        raise portal_media.MediaError(409, "Prepared local media is unavailable")
    with service.lease(path, generation, kind, audio=audio) as hit:
        if hit is None or query["rendition"] != [hit[1]]:
            raise portal_media.MediaError(409, "Prepared local media changed or expired")
        with portal_media.stream_slot():
            portal_media.serve_direct(handler, hit[0], mime, head=head,
                                      expected_generation=hit[1], write_headers=write_headers)


def _tracks(handler, path, kind, query, *, head):
    """Bounded soundtrack evidence for this exact source generation (#5030)."""
    if head:
        raise portal_media.MediaError(400, "Track information requires an explicit request")
    generation = _generation(path)
    if query["generation"] != [generation]:
        raise portal_media.MediaError(409, "Local preview source changed")
    if not _confirmed(handler):
        raise portal_media.MediaError(403, "Local track information requires session confirmation")
    service = handler.server.local_renditions.get(create=True)
    if service is None:
        raise portal_media.MediaError(503, "Local track information is unavailable")
    state, rows = service.describe(path, generation, kind)
    if state == "ready":
        handler._send(200, {"ok": True, "generation": generation, "audio_tracks": rows})
        return
    if state in {"verifying", "busy"}:
        handler._send(202, {"ok": True, "state": state, "generation": generation})
        return
    raise portal_media.MediaError(409 if state == "stale" else 422,
                                  "Local soundtrack information is unavailable")


def _progressive(handler, path, query, *, head, write_headers):
    """Playlist, init and fragments of the bounded prepared alternative (#5032).

    Source authority is re-checked now (the caller resolved the queue item and
    ACL; the live generation must still match). Names are matched against the
    ledger and bytes come from the store only after size and digest verify, so
    no request input ever becomes a filesystem path.
    """
    generation = _generation(path)
    if query["generation"] != [generation]:
        raise portal_media.MediaError(409, "Local preview source changed")
    registry = getattr(handler.server, "local_progressive", None)
    entry = None if registry is None else registry.get(generation)
    snapshot = None if entry is None else entry[0].snapshot(generation)
    if snapshot is None:
        raise portal_media.MediaError(409, "Prepared local media is unavailable")
    name = query["progressive"][0]
    if name == "playlist.m3u8":
        text = portal_local_progressive.playlist(snapshot, generation)
        if text is None:
            raise portal_media.MediaError(409, "Prepared local media is still preparing")
        data, mime = text.encode("ascii"), "application/vnd.apple.mpegurl"
    else:
        found = portal_local_progressive.resolve(snapshot, name)
        if found is None:
            raise portal_media.MediaError(404, "Prepared fragment is not available")
        kind, size, digest, _start, _end = found
        key = "init" if kind == "init" else int(name[:-4])
        data = entry[1].read(key, size, digest)
        if data is None:
            raise portal_media.MediaError(409, "Prepared local media changed or expired")
        mime = "video/mp4"
    try:
        span = portal_media.parse_range(handler.headers.get("Range"), len(data))
    except portal_media.MediaError as exc:
        write_headers(exc.status, {"Content-Range": f"bytes */{len(data)}",
                                   "Content-Length": "0"})
        return
    first, last = (0, len(data) - 1) if span is None else span
    headers = {"Content-Type": mime, "Content-Length": str(last - first + 1),
               "Accept-Ranges": "bytes"}
    if span is not None:
        headers["Content-Range"] = f"bytes {first}-{last}/{len(data)}"
    write_headers(200 if span is None else 206, headers)
    if not head:
        try:
            handler.wfile.write(data[first:last + 1])
        except OSError:
            return


def _from_server(handler, path, query, *, head, write_headers):
    """A film on the home's media server (#493): this device opens it by itself or not at all."""
    mime = portal_screens.direct_mime(path.suffix)
    if not mime or not set(query) <= {"preview", "generation"}:
        raise portal_media.MediaError(415, "This device cannot open this film. Play it on a screen.")
    if "generation" in query:
        with portal_media.stream_slot():
            portal_media.serve_direct(handler, path, mime, head=head,
                                      expected_generation=query["generation"][0], write_headers=write_headers)
        return
    if head:
        raise portal_media.MediaError(400, "A local preview generation is required")
    with portal_media.opened(handler, path) as (_file, _size, generation):
        handler._send(200, {"ok": True, "generation": generation(), "mime": mime,
                            "start": portal_media.of_server(handler, str(path), "begin")})


def serve(handler, info, query, *, head, write_headers):
    """Fresh queue resolution by the caller; no client path or digest trust."""
    if not _valid(query):
        raise portal_media.MediaError(400, "Invalid local preview request")
    path = Path(info["path"])
    kind = portal_screens.media_kind(path.suffix)
    if not path.is_absolute() or kind is None:
        raise portal_media.MediaError(415, "This file needs a compatible local preview format")
    if server_films.parts(path) is not None:
        return _from_server(handler, path, query, head=head, write_headers=write_headers)
    if "progressive" in query:
        return _progressive(handler, path, query, head=head, write_headers=write_headers)
    if "tracks" in query:
        return _tracks(handler, path, kind, query, head=head)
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
