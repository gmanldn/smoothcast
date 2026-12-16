"""Small authenticated control messages for Smart Share peer transfers."""
from __future__ import annotations

import re
from typing import Callable

import mesh_model

VERSION = 1
_SHARE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_JOB = re.compile(r"[A-Za-z0-9_-]{8,64}\Z")
_REQUEST = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")
_UPLOAD = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_CONTENT_KEY = re.compile(r"[0-9a-f]{64}\Z")


class ShareWireError(ValueError):
    """Malformed share-control message."""


def ticket_request(share: str, request: str) -> dict:
    return {"v": VERSION, "t": "ticket", "share": share, "request": request}


def revoke_request(job: str, request: str) -> dict:
    return {"v": VERSION, "t": "revoke", "job": job, "request": request}


def media_revocation_request(upload_id: str, content_key: str, request: str) -> dict:
    return {"v": VERSION, "t": "media_revoke", "upload": upload_id,
            "content_key": content_key, "request": request}


def parse(message: object) -> dict:
    if not isinstance(message, dict) or message.get("v") != VERSION:
        raise ShareWireError("unsupported message")
    kind = message.get("t")
    if kind == "ticket":
        if (set(message) != {"v", "t", "share", "request"}
                or not isinstance(message["share"], str) or not _SHARE.fullmatch(message["share"])
                or not isinstance(message["request"], str) or not _REQUEST.fullmatch(message["request"])):
            raise ShareWireError("invalid ticket request")
    elif kind == "revoke":
        if (set(message) != {"v", "t", "job", "request"}
                or not isinstance(message["job"], str) or not _JOB.fullmatch(message["job"])
                or not isinstance(message["request"], str) or not _REQUEST.fullmatch(message["request"])):
            raise ShareWireError("invalid revoke request")
    elif kind == "media_revoke":
        if (set(message) != {"v", "t", "upload", "content_key", "request"}
                or not isinstance(message["upload"], str) or not _UPLOAD.fullmatch(message["upload"])
                or not isinstance(message["content_key"], str)
                or not _CONTENT_KEY.fullmatch(message["content_key"])
                or not isinstance(message["request"], str) or not _REQUEST.fullmatch(message["request"])):
            raise ShareWireError("invalid media revocation request")
    else:
        raise ShareWireError("unknown share operation")
    return message


class ShareWorker:
    """Source-node handler; recipient identity/address come from RPC auth."""

    def __init__(self, issue: Callable[[str, str, str], dict | None],
                 revoke: Callable[[str, str], bool],
                 revoke_media: Callable[[str, str, str], bool] | None = None) -> None:
        self.issue, self.revoke_ticket = issue, revoke
        self.revoke_media = revoke_media

    def handle(self, message: object, *, sender: str, sender_ip: str) -> dict:
        try:
            parsed = parse(message)
        except ShareWireError:
            return {"ok": False, "verdict": "invalid"}
        if not mesh_model.is_lan_address(sender_ip) or not isinstance(sender, str) or not sender:
            return {"ok": False, "verdict": "unavailable"}
        if parsed["t"] == "ticket":
            ticket = self.issue(parsed["share"], sender, sender_ip)
            if not isinstance(ticket, dict):
                return {"ok": False, "verdict": "unavailable", "request": parsed["request"]}
            return {"ok": True, "verdict": "ticket", "request": parsed["request"], **ticket}
        if parsed["t"] == "media_revoke":
            accepted = (self.revoke_media is not None and
                        self.revoke_media(sender, parsed["upload"], parsed["content_key"]))
            return {"ok": bool(accepted), "verdict": "media_revoked" if accepted else "unavailable",
                    "request": parsed["request"]}
        revoked = self.revoke_ticket(parsed["job"], sender)
        return {"ok": bool(revoked), "verdict": "revoked" if revoked else "unavailable",
                "request": parsed["request"]}


class ShareCoordinator:
    """Requester-side pnode coordinator for scoped source tickets."""

    def __init__(self, send: Callable[[str, dict], dict]) -> None:
        self.send = send

    def ticket(self, source_node: str, share_token: str, request: str) -> dict:
        reply = self.send(source_node, ticket_request(share_token, request))
        if (not isinstance(reply, dict) or reply.get("ok") is not True
                or reply.get("verdict") != "ticket" or reply.get("request") != request
                or type(reply.get("port")) is not int or not 1 <= reply["port"] <= 65535
                or not isinstance(reply.get("job"), str) or not _JOB.fullmatch(reply["job"])
                or not isinstance(reply.get("token"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", reply["token"])
                or type(reply.get("size")) is not int or not 0 < reply["size"] <= (1 << 53) - 1
                or not isinstance(reply.get("sha256"), str)
                or not _CONTENT_KEY.fullmatch(reply["sha256"])
                or not isinstance(reply.get("origin_upload_id"), str)
                or not _UPLOAD.fullmatch(reply["origin_upload_id"])
                or reply.get("content_key") != reply["sha256"]):
            raise ConnectionError("source did not issue a valid share ticket")
        return reply

    def revoke(self, source_node: str, job: str, request: str) -> bool:
        reply = self.send(source_node, revoke_request(job, request))
        return (isinstance(reply, dict) and reply.get("ok") is True
                and reply.get("verdict") == "revoked" and reply.get("request") == request)

    def revoke_media(self, source_node: str, upload_id: str, content_key: str,
                     request: str) -> bool:
        message = media_revocation_request(upload_id, content_key, request)
        reply = self.send(source_node, message)
        return (isinstance(reply, dict) and reply.get("ok") is True
                and reply.get("verdict") == "media_revoked" and reply.get("request") == request)
