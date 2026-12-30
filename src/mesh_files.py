"""Serve and proxy house media by content key (issue #422).

``GET /mesh/file/<content_key>`` answers with ranged bytes: from this node's
shared library when it holds the file, otherwise by proxying HTTP Range
requests to a peer that does, so any receiver or transcoder only needs to talk
to one nearby node. Bounded buffers, bounded concurrency, resume on hiccups.
"""
from __future__ import annotations

from http.client import HTTPConnection, HTTPException
from functools import lru_cache
import mimetypes
import re
from pathlib import Path
import threading
from typing import Callable
from urllib.parse import urlsplit

import egress
import media_activity
from mesh_file_wire import (KEY, _CONTENT_RANGE, _matches_request, _valid_resume as _valid_resume,
                            drop_range_for_if_range, identity_body, parse_wire_uint, pump_stream,
                            valid_unsatisfied_range)
import portal_media

CHUNK = 1024 * 1024
MAX_RETRIES = 3
TIMEOUT = 5.0
HOP_HEADER = "X-SmoothCast-Hop"


def _safe_peer_content_type(value: str | None) -> str:
    """Keep peer media labels away from active document MIME types."""
    media_type = (value or "").split(";", 1)[0].strip().lower()
    if re.fullmatch(r"(?:audio|video)/[a-z0-9][a-z0-9.+_-]*", media_type):
        return media_type
    return "application/octet-stream"


_GENERATION = re.compile(r"[0-9A-Za-z._-]{1,128}")


DIGEST_MAX_BYTES = 64 * 1024**3   # 900 s reads this much at 80 MB/s; larger is not offered
_HASHING = threading.Lock()      # one whole-file hash at a time: a peer can ask for many


@lru_cache(maxsize=64)
def _sha256(path: str, generation: str) -> str:
    import portal_local_rendition    # the hardened, bounded full digest; no second opener here
    return portal_local_rendition.verified_digest(Path(path), generation, max_bytes=DIGEST_MAX_BYTES,
                                                  timeout=portal_local_rendition.MAX_SECONDS)


def _with_digest(local: Path, handler, head: bool, write_headers):
    """Offer the whole-file SHA-256 a peer checks its finished copy against (#9318)."""
    def write(status: int, headers: dict) -> None:
        if local.stat().st_size > DIGEST_MAX_BYTES:    # never promise what cannot be delivered
            return write_headers(status, headers)
        headers = {**headers, "X-SmoothCast-Digest": "sha256"}
        if head and status == 200 and handler.headers.get("X-SmoothCast-Want-Digest") == "sha256":
            import portal_local_rendition
            with _HASHING:
                # From an open file, as the digest checks it: on Windows a path's stat differs.
                headers["X-SmoothCast-SHA256"] = _sha256(str(local), portal_local_rendition._generation(local))
        write_headers(status, headers)
    return write


def key_from_path(path: str) -> str | None:
    prefix = "/mesh/file/"
    if not path.startswith(prefix):
        return None
    key = path[len(prefix):]
    return key if KEY.fullmatch(key) else None


class MeshFiles:
    def __init__(self, resolve_local: Callable[[str], "Path | None"],
                 peers_with: Callable[[str], list[str]],
                 peer_url: Callable[[str], str | None], *,
                 connect=HTTPConnection) -> None:
        self.resolve_local, self.peers_with, self.peer_url = resolve_local, peers_with, peer_url
        self._connect = connect

    def open_playback_source(self, key: str):
        """Worker-only admission for a peer-held decoder source (no full copy)."""
        from mesh_playback_source import open_source
        return open_source(self, key)

    # -- entry point -------------------------------------------------------
    def serve(self, handler, key: str, *, head: bool, write_headers) -> None:
        drop_range_for_if_range(handler.headers)
        proxied = handler.headers.get(HOP_HEADER) is not None
        local = self.resolve_local(key)
        if local is not None:
            mime = mimetypes.guess_type(str(local))[0] or "application/octet-stream"
            with portal_media.stream_slot():
                portal_media.serve_direct(handler, local, mime, head=head,
                                          mesh_generation=True,
                                          write_headers=_with_digest(local, handler, head,
                                                                     write_headers))
            return
        if proxied:  # a proxied request is never proxied again (no loops)
            raise portal_media.MediaError(404, "That media is not available right now")
        for origin in self.peers_with(key):
            url = self.peer_url(origin)
            if url and self._proxy(handler, key, url, head=head, write_headers=write_headers):
                return
        raise portal_media.MediaError(404, "That media is not available right now")

    # -- proxy -------------------------------------------------------------
    def _open(self, url: str, key: str, range_header: str | None, head: bool, *,
              timeout: float = TIMEOUT):
        parts = urlsplit(url)
        host = parts.hostname or ""
        egress.check_url(url, schemes=("http",), allow_lan=True, allow_loopback=True,
                         allow_public=False)  # EgressDenied is an OSError: not on the home LAN
        conn = self._connect(host, parts.port or 80, timeout=timeout)
        authority = f"[{host}]" if ":" in host else host
        if parts.port:
            authority = f"{authority}:{parts.port}"
        headers = {"Host": authority, HOP_HEADER: "1"}
        if range_header:
            headers["Range"] = range_header
        try:
            conn.request("HEAD" if head else "GET", f"/mesh/file/{key}", headers=headers)
            return conn, conn.getresponse()
        except BaseException:  # noqa: BLE001 - close the half-open connection then re-raise
            # No caller owns the connection until getresponse succeeds.
            conn.close()
            raise

    def _proxy(self, handler, key: str, url: str, *, head: bool, write_headers) -> bool:
        range_header = handler.headers.get("Range")
        try:
            conn, reply = self._open(url, key, range_header, head)
        except (OSError, HTTPException, ValueError):  # ValueError: malformed peer URL (port, IPv6)
            return False
        try:
            if reply.status not in (200, 206):
                if reply.status == 416:
                    content_range = reply.getheader("Content-Range")
                    if not valid_unsatisfied_range(range_header, content_range):
                        return False
                    write_headers(416, {"Content-Length": "0",
                                        "Content-Range": content_range})
                    return True
                return False
            if not identity_body(reply):
                return False
            headers = {"Content-Type": _safe_peer_content_type(reply.getheader("Content-Type")),
                       "Accept-Ranges": "bytes",
                       "Content-Security-Policy": "default-src 'none'; sandbox"}
            generation = reply.getheader("X-SmoothCast-Generation")
            if generation is not None and _GENERATION.fullmatch(generation) is None:
                # A peer value is copied into our response line by line; a folded, CRLF or
                # oversized value must fail this route, never reach send_header.
                return False
            if generation is not None:
                # Internal generation only; do not expose origin filesystem identity.
                headers["X-SmoothCast-Generation"] = generation
            length = parse_wire_uint(reply.getheader("Content-Length"))
            if length is None:
                return False
            headers["Content-Length"] = str(length)
            start = 0
            # A full 200 response can still be resumed by an exact 206 Range.
            total = str(length) if reply.status == 200 else None
            if range_header is not None and reply.status == 200:
                # An upstream that ignores Range cannot satisfy a seeking client.
                return False
            if reply.status == 206:
                match = _CONTENT_RANGE.fullmatch(reply.getheader("Content-Range") or "")
                if match is None:
                    return False
                first, last, size = (parse_wire_uint(v) for v in match.groups())
                if (first is None or last is None or size is None
                        or last < first or last >= size or length != last - first + 1):
                    return False
                start = first
                headers["Content-Range"] = reply.getheader("Content-Range") or ""
                total = str(size)
                if not _matches_request(range_header, 206, start, last, size):
                    return False
            if head or length == 0:
                write_headers(reply.status, headers)
                return True
            # Acquire capacity BEFORE sending HTTP success. A full stream pool
            # must produce a real 503, not corrupt an already committed 200/206.
            with portal_media.stream_slot(), media_activity.shared.serving(
                    portal_media._peer(handler), "mesh") as sent:
                write_headers(reply.status, headers)
                wfile = handler.wfile
                handler.wfile = media_activity.CountedWriter(wfile, sent)
                try:
                    self._pump(handler, key, url, conn, reply, start, length, total,
                               reply.getheader("ETag"), generation)
                finally:
                    handler.wfile = wfile
            return True
        finally:
            conn.close()

    def _pump(self, handler, key: str, url: str, conn, reply, start: int, length: int,
              total: str | None, etag: str | None,
              generation: str | None = None) -> None:
        # Preserve the public test/runtime method while keeping wire logic small.
        pump_stream(self._open, handler, key, url, conn, reply, start, length,
                    total, etag, generation, chunk_size=CHUNK,
                    max_retries=MAX_RETRIES)
