"""GTK-free ``cast_upload`` and ``command`` portal operations (#2007 step 2).

These branches of ``cast_portal.PortalController._portal_handle`` called the GTK
window directly. They now take a window-shaped ``host`` (``set_selection``,
``_cast_path``, ``_portal_queue_action``, ``_portal_upload_target`` and friends,
all already GTK-free on the room services) plus an injected ``clock``, so a
headless owner serves the identical behaviour. Nothing here imports ``gi``.
"""
from __future__ import annotations

import time
from typing import Callable

import cast_first_paint
import portal_commands
from portal_errors import PortalRequestError

ACCEPTED_MESSAGE = "Cast request submitted; receiver confirmation is pending."
EXISTING_CAST_MESSAGE = "Already on this computer, casting now."
EXISTING_QUEUE_MESSAGE = "Already on this computer, added to Up Next."
DUPLICATE_MESSAGE = "Cast request already submitted. Check Now Playing for receiver status."


def command(host, payload: dict) -> object:
    """Run a fenced mutation envelope through ``portal_commands``."""
    envelope = payload.get("envelope")
    fence = getattr(host, "_portal_fence", None)
    if not isinstance(envelope, portal_commands.MutationEnvelope) or fence is None:
        raise PortalRequestError(400, "Invalid command envelope")
    return portal_commands.run_mutation(host, fence, envelope)


def cast_upload(host, payload: dict, *,
                clock: Callable[[], float] = time.monotonic) -> str:
    """Start casting an uploaded file now, as a revision-fenced priority queue move."""
    upload_id = payload.get("upload_id")
    early = bool(payload.get("early"))
    accepted_uploads = getattr(host, "_portal_accepted_uploads", None)
    if accepted_uploads is None:
        accepted_uploads = host._portal_accepted_uploads = set()
    if upload_id in accepted_uploads:
        return DUPLICATE_MESSAGE
    target = payload.get("cast_target")
    if target is not None and host._portal_upload_target()["target_id"] != target:
        raise PortalRequestError(
            409, "Casting target changed. The upload has not been sent to another receiver.")
    path = host._portal_upload_path(payload)
    if host.busy:
        raise PortalRequestError(409, "SmoothCast is finishing another command")
    # A rejected request or duplicate contribution must not rename media.
    if str(path) not in host.queue and str(path) != host.now_playing:
        host._portal_note_display_name(path, payload.get("name"))
    cast_first_paint.note(host, path, payload.get("duration"))  # #4000 ruling 3
    if upload_id:
        accepted_uploads.add(upload_id)
        if early:
            # Tracked only until it is confirmed playing or declared
            # stale; a failed early cast is discarded so the finished
            # file is cast instead.
            casting = getattr(host, "_portal_cast_uploads", None)
            if casting is None:
                casting = host._portal_cast_uploads = {}
            casting[upload_id] = (str(path), clock())
    try:
        host.set_selection(str(path))
        # Explicit Cast Now is a priority queue operation, not an append.
        # Resolve by stable ID and use the same revision-fenced mutation
        # as browser queue edits so GTK and web retain the same order.
        if str(path) in host.queue and host.queue.index(str(path)) > 0:
            from cast_portal_queue import portal_queue_id
            host._portal_queue_action("queue_move", {
                "id": portal_queue_id(str(path)), "position": 0,
                "queue_revision": host._portal_observe_queue(),
            })
        # A partial file must not be direct-cast (catt would stream a
        # truncated file); force the growing-file HLS transcode instead.
        host._portal_early = early
        reason = host._cast_path(path, 0)
        if reason is not None:
            raise PortalRequestError(409, reason)
    except Exception:  # noqa: BLE001 - a failed submission is not an accepted cast; undo dedupe then re-raise
        # A failed synchronous submission is not an accepted cast.
        # Otherwise the same upload ID is silently ignored on retry.
        if upload_id:
            accepted_uploads.discard(upload_id)
            getattr(host, "_portal_cast_uploads", {}).pop(upload_id, None)
        raise
    finally:
        host._portal_early = False
    return ACCEPTED_MESSAGE


def reuse_existing(server, token: str, body: dict, *, queue_only: bool,
                   cast_target: str | None, client: str) -> dict | None:
    """Cast or queue the requester's verified stored copy instead of re-uploading (#4014).

    ``body["fingerprint"]`` is the browser's v3 sampled fingerprint. Only the
    requesting session's own completed uploads are considered; any miss
    (including another guest's file) returns None so the caller uploads
    exactly as before. The new request's confirmed target is used, never the
    stored upload's old one, and the Play now lane is respected.
    """
    uploads = server.uploads
    fingerprint = body.get("fingerprint")
    key = server._session_key(token)
    if uploads is None or fingerprint is None or not server.session_key_active(key):
        return None  # A revoked session takes the ordinary path, which refuses it.
    match = uploads.find_existing(token, body.get("name"), body.get("size"), fingerprint)
    if match is None:
        return None
    queue_only = bool(queue_only or match["audio_only"] or uploads.cast_lane_busy())
    server.dispatch("queue_add" if queue_only else "cast_upload", {
        # No upload_id: the original receipt's dedupe must not swallow a new request.
        "path": str(match["path"]), "name": match["name"],
        "upload_id": None, "early": False, "duration": body.get("duration"),
        "cast_target": None if queue_only else cast_target,
        "_portal_source": "upload", "client": client,
        "_portal_auth_key": key,
    })
    return {"existing": match["id"], "queue_only": queue_only,
            "message": EXISTING_QUEUE_MESSAGE if queue_only else EXISTING_CAST_MESSAGE}
