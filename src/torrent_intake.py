"""Recognise a user-supplied .torrent file as the magnet it names.

Only the authenticated infohash leaves this module: the file's trackers,
webseeds and DHT nodes are never read, so the job that follows is exactly the
one a pasted magnet creates. Nothing here starts, journals or stores anything.
"""
from __future__ import annotations

import base64
import binascii
import hashlib

import bencode_lite
import guest_messages
import indexers
import link_acquisition

MAX_TORRENT_BYTES = 2 * 1024**2  # the inspector's own metadata bound
MAX_BODY = 4 * ((MAX_TORRENT_BYTES + 2) // 3) + 256  # base64 plus the JSON envelope


def inspect_file(data: bytes) -> dict:
    """Canonical magnet, chosen media name and size; ``LinkError`` otherwise."""
    if len(data) > MAX_TORRENT_BYTES:
        raise link_acquisition.LinkError(413, "That torrent file is larger than 2 MiB.")
    try:
        parser = bencode_lite.Bencode(data)
        parser.read()
        if parser.info is None:
            raise ValueError("missing info")
    except (ValueError, TypeError, RecursionError, IndexError, OverflowError):
        raise link_acquisition.LinkError(422, "That is not a readable .torrent file.") from None
    digest = hashlib.sha1(parser.info).hexdigest()  # BitTorrent v1 identity
    media = link_acquisition.inspect_torrent(data, digest)
    return {"url": link_acquisition.Source("magnet", digest).url,
            "name": media.relative.name, "size": media.size}


def listed(ticket: str) -> str:
    """The magnet link for a picked indexer result that had only a .torrent link (#10479).

    Its file passes the same check as one a guest uploads, and only its infohash is used.
    """
    try:
        found = indexers.picked(ticket)
    except indexers.Fault:
        raise link_acquisition.LinkError(
            502, "The indexer did not hand over that torrent. Try again, or pick another result.") from None
    if found is None:
        raise link_acquisition.LinkError(410, "That result is no longer available. Search again.")
    digest = found["digest"]
    if digest is None:
        answer = found["answer"]
        digest = answer if isinstance(answer, str) else inspect_file(answer)["url"][-40:]
        indexers.remember_pick(ticket, digest)
    # The download then shows the title it was listed with, as for a result found by infohash.
    link_acquisition._MAGNET_CACHE.put(("file", ticket), [{"id": digest, "title": found["title"], "size": found["size"]}])
    return link_acquisition.Source("magnet", digest).url


def post(handler, body: dict):
    """``POST /api/link-jobs/inspect``; the caller has applied the route gates."""
    jobs = handler.server.link_jobs
    if jobs is None:
        return handler._error(503, guest_messages.LINK_DOWNLOADS_OFF)
    try:
        if not jobs.owner_active(handler.server._session_key(handler._cookie_token() or "")):
            return handler._error(401, guest_messages.ACCESS_REMOVED)
        if not jobs.capabilities().get("magnet"):
            return handler._error(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
        encoded = body.get("torrent")
        try:
            if not isinstance(encoded, str):
                raise ValueError
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return handler._error(400, "The torrent file could not be read.")
        return handler._send(200, {"ok": True, **inspect_file(data)})
    except link_acquisition.LinkError as exc:
        return handler._error(exc.status, exc.message)
