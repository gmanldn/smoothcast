"""Small authenticated control messages for Smart Share peer transfers."""
from __future__ import annotations

import re
from typing import Callable

import mesh_model
import mesh_share_revocation_rpc as revocation_rpc

VERSION = 1
_SHARE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_JOB = re.compile(r"[A-Za-z0-9_-]{8,64}\Z")
_REQUEST = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")


class ShareWireError(ValueError):
    """Malformed share-control message."""


def ticket_request(share: str, request: str) -> dict:
    return {"v": VERSION, "t": "ticket", "share": share, "request": request}


def revoke_request(job: str, request: str) -> dict:
    return {"v": VERSION, "t": "revoke", "job": job, "request": request}


def media_revocation_request(upload_id: str, content_key: str, request: str) -> dict:
    return revocation_rpc.request(upload_id, content_key, request)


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
    elif kind == "backup":
        if not _valid_backup(message):
            raise ShareWireError("invalid backup offer")
    elif kind == "media_revoke":
        try:
            return revocation_rpc.parse(message)
        except ValueError as exc:
            raise ShareWireError(str(exc)) from exc
    else:
        raise ShareWireError("unknown share operation")
    return message


def _valid_backup(message: dict) -> bool:
    ticket = message.get("ticket")
    return (set(message) - {"ticket"} == {"v", "t", "upload", "name", "size", "sha256", "request"}
            and isinstance(message["upload"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", message["upload"]) is not None
            and isinstance(message["name"], str) and 0 < len(message["name"]) <= 512
            and type(message["size"]) is int and 0 < message["size"] <= (1 << 53) - 1
            and isinstance(message["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", message["sha256"]) is not None
            and isinstance(message["request"], str) and _REQUEST.fullmatch(message["request"]) is not None
            and (ticket is None or (isinstance(ticket, dict) and set(ticket) == {"job", "port", "token"}
                                    and isinstance(ticket["job"], str) and _JOB.fullmatch(ticket["job"]) is not None
                                    and type(ticket["port"]) is int and 1 <= ticket["port"] <= 65535
                                    and isinstance(ticket["token"], str)
                                    and _REQUEST.fullmatch(ticket["token"]) is not None)))


class ShareWorker:
    """Source-node handler; recipient identity/address come from RPC auth."""

    def __init__(self, issue: Callable[[str, str, str], dict | None],
                 revoke: Callable[[str, str], bool],
                 revoke_media: Callable[[str, str, str], bool] | None = None,
                 backup: Callable[[dict, str, str], str] | None = None) -> None:
        self.issue, self.revoke_ticket = issue, revoke
        self.revoke_media, self.backup = revoke_media, backup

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
        if parsed["t"] == "backup":
            verdict = self.backup(parsed, sender, sender_ip) if self.backup is not None else "refused"
            return {"ok": verdict != "refused", "verdict": verdict, "request": parsed["request"]}
        if parsed["t"] == "media_revoke":
            return revocation_rpc.worker_reply(self.revoke_media, parsed, sender)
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
                or not revocation_rpc.valid_identity(reply)):
            raise ConnectionError("source did not issue a valid share ticket")
        return reply

    def revoke(self, source_node: str, job: str, request: str) -> bool:
        reply = self.send(source_node, revoke_request(job, request))
        return (isinstance(reply, dict) and reply.get("ok") is True
                and reply.get("verdict") == "revoked" and reply.get("request") == request)

    def revoke_media(self, source_node: str, upload_id: str, content_key: str,
                     request: str) -> bool:
        return revocation_rpc.coordinator_revoke(
            self.send, source_node, upload_id, content_key, request)
