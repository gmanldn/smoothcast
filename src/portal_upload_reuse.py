"""Reuse a requester's verified stored upload instead of re-uploading (#4014).

GTK-free; split from ``portal_cast_upload`` to keep that module small.
"""
from __future__ import annotations

EXISTING_CAST_MESSAGE = "Already on this computer, casting now."
EXISTING_QUEUE_MESSAGE = "Already on this computer, added to Up Next."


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
