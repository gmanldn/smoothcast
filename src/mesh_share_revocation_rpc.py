"""Identity-scoped revocation messages for authenticated Smart Share RPC."""
from __future__ import annotations

import re

_UPLOAD = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_KEY = re.compile(r"[0-9a-f]{64}\Z")
_REQUEST = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")


def request(upload: str, content_key: str, request_id: str) -> dict:
    return {"v": 1, "t": "media_revoke", "upload": upload,
            "content_key": content_key, "request": request_id}


def parse(message: dict) -> dict:
    if (set(message) != {"v", "t", "upload", "content_key", "request"}
            or not isinstance(message["upload"], str) or not _UPLOAD.fullmatch(message["upload"])
            or not isinstance(message["content_key"], str) or not _KEY.fullmatch(message["content_key"])
            or not isinstance(message["request"], str) or not _REQUEST.fullmatch(message["request"])):
        raise ValueError("invalid media revocation request")
    return message


def worker_reply(callback, message: dict, sender: str) -> dict:
    accepted = callback is not None and callback(sender, message["upload"], message["content_key"])
    return {"ok": bool(accepted), "verdict": "media_revoked" if accepted else "unavailable",
            "request": message["request"]}


def coordinator_revoke(send, source_node: str, upload_id: str, content_key: str,
                       request_id: str) -> bool:
    reply = send(source_node, request(upload_id, content_key, request_id))
    return (isinstance(reply, dict) and reply.get("ok") is True
            and reply.get("verdict") == "media_revoked" and reply.get("request") == request_id)


def valid_identity(reply: dict) -> bool:
    return (isinstance(reply.get("origin_upload_id"), str)
            and _UPLOAD.fullmatch(reply["origin_upload_id"]) is not None
            and isinstance(reply.get("sha256"), str)
            and _KEY.fullmatch(reply["sha256"]) is not None
            and reply.get("content_key") == reply["sha256"])
