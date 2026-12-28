"""Bounded durable origin and peer tombstones for room media removal."""
from __future__ import annotations

import re

MAX_REVOCATIONS = 1024
MAX_RECIPIENTS = 64
PEER_TTL = 30 * 86400
_NODE = re.compile(r"[0-9a-f]{32}\Z")
_UPLOAD = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_KEY = re.compile(r"[0-9a-f]{64}\Z")


def init(owner) -> None:
    owner._origin_revocations = {}
    owner._peer_revocations = {}


def clean(row: object, *, origin: bool) -> dict | None:
    if not isinstance(row, dict):
        return None
    node, upload, digest = row.get("origin_node_id"), row.get("upload_id"), row.get("content_key")
    if (not isinstance(node, str) or not _NODE.fullmatch(node)
            or not isinstance(upload, str) or not _UPLOAD.fullmatch(upload)
            or not isinstance(digest, str) or not _KEY.fullmatch(digest)):
        return None
    stamp_key = "created_at" if origin else "received_at"
    stamp = row.get(stamp_key)
    if not isinstance(stamp, (int, float)) or stamp < 0:
        return None
    result = {"origin_node_id": node, "upload_id": upload, "content_key": digest,
              stamp_key: float(stamp)}
    if origin:
        peers = row.get("pending")
        if not isinstance(peers, list) or len(peers) > MAX_RECIPIENTS:
            return None
        if any(not isinstance(peer, str) or not _NODE.fullmatch(peer) for peer in peers):
            return None
        result["pending"] = sorted(set(peers))
    return result


def key(row: dict) -> tuple[str, str, str]:
    return row["origin_node_id"], row["upload_id"], row["content_key"]


def load(owner, raw: dict) -> None:
    origin_rows = raw.get("origin_revocations", [])
    for item in origin_rows if isinstance(origin_rows, list) else ():
        row = clean(item, origin=True)
        if row is not None:
            owner._origin_revocations[key(row)] = row
    peer_rows = raw.get("peer_revocations", [])
    for item in peer_rows if isinstance(peer_rows, list) else ():
        row = clean(item, origin=False)
        if row is None:
            continue
        identity = key(row)
        retained = any(entry.get("peer_received") is True and
                       (entry.get("origin_node_id"), entry.get("origin_upload_id"),
                        entry.get("source_digest")) == identity
                       for entry in owner._entries.values())
        if row["received_at"] + PEER_TTL > owner._clock() or retained:
            owner._peer_revocations[identity] = row
    owner._origin_revocations = dict(list(owner._origin_revocations.items())[-MAX_REVOCATIONS:])
    owner._peer_revocations = dict(list(owner._peer_revocations.items())[-MAX_REVOCATIONS:])


def serialise(owner) -> dict:
    return {"origin_revocations": list(owner._origin_revocations.values()),
            "peer_revocations": list(owner._peer_revocations.values())}


def peer_fields(row: dict) -> dict:
    node, upload = row.get("origin_node_id"), row.get("origin_upload_id")
    return {"origin_node_id": node if isinstance(node, str) and _NODE.fullmatch(node) else "",
            "origin_upload_id": upload if isinstance(upload, str) and _UPLOAD.fullmatch(upload) else ""}


def note_peer_complete(owner, upload_id: str, verified_stat: tuple[int, int, int],
                       origin_node_id: str, origin_upload_id: str) -> bool:
    if (not isinstance(verified_stat, tuple) or len(verified_stat) != 3
            or any(type(value) is not int or value < 0 for value in verified_stat)):
        raise ValueError("invalid verified file identity")
    with owner._lock:
        entry = owner._entries.get(upload_id)
        if (entry is None or not entry["storage_only"] or not entry["source_digest"]
                or entry.get("origin_node_id") != origin_node_id
                or entry.get("origin_upload_id") != origin_upload_id
                or not origin_node_id or not origin_upload_id
                or has_peer(owner, origin_node_id, origin_upload_id, entry["source_digest"])):
            return False
        entry["peer_received"], entry["verified_stat"] = True, list(verified_stat)
        entry["state"], entry["updated_at"] = "complete", owner._clock()
        owner._save(strict=True)
        return True


def remove(owner, public_id: str, origin_node_id: str, content_key: str) -> list[str] | None:
    from share_ledger_text import entry_id

    if not isinstance(origin_node_id, str) or not _NODE.fullmatch(origin_node_id):
        return None
    if not isinstance(content_key, str) or not _KEY.fullmatch(content_key):
        return None
    with owner._lock:
        entry = next((e for e in owner._entries.values()
                      if entry_id(e["upload_id"]) == public_id), None)
        if entry is None or entry.get("source_digest") != content_key:
            return None
        pending = entry.get("issued_to", [])
        if (not isinstance(pending, list) or len(pending) > MAX_RECIPIENTS
                or any(not isinstance(peer, str) or not _NODE.fullmatch(peer) for peer in pending)):
            return None
        identity = (origin_node_id, entry["upload_id"], content_key)
        previous_revocation = owner._origin_revocations.get(identity)
        if previous_revocation is None and pending and len(owner._origin_revocations) >= MAX_REVOCATIONS:
            return None
        del owner._entries[entry["upload_id"]]
        removed_tokens = {token: upload for token, upload in owner._share_tokens.items()
                          if upload == entry["upload_id"]}
        for token in removed_tokens:
            del owner._share_tokens[token]
        if previous_revocation is None and pending:
            owner._origin_revocations[identity] = {
                "origin_node_id": origin_node_id, "upload_id": entry["upload_id"],
                "content_key": content_key, "created_at": owner._clock(),
                "pending": sorted(set(pending))}
        try:
            owner._save(strict=True)
        except OSError:
            owner._entries[entry["upload_id"]] = entry
            owner._share_tokens.update(removed_tokens)
            if previous_revocation is None:
                owner._origin_revocations.pop(identity, None)
            raise
        return sorted(set(pending))


def accept(owner, origin_node_id: str, upload_id: str, content_key: str) -> bool:
    row = clean({"origin_node_id": origin_node_id, "upload_id": upload_id,
                 "content_key": content_key, "received_at": owner._clock()}, origin=False)
    if row is None:
        return False
    identity = key(row)
    with owner._lock:
        expire(owner)
        if identity in owner._peer_revocations:
            return True
        if len(owner._peer_revocations) >= MAX_REVOCATIONS:
            return False
        owner._peer_revocations[identity] = row
        try:
            owner._save(strict=True)
        except OSError:
            owner._peer_revocations.pop(identity, None)
            return False
        return True


def pending(owner, recipient_node_id: str) -> list[dict]:
    if not isinstance(recipient_node_id, str) or not _NODE.fullmatch(recipient_node_id):
        return []
    with owner._lock:
        return [{**row, "pending": list(row["pending"])}
                for row in owner._origin_revocations.values()
                if recipient_node_id in row["pending"]]


def outbox(owner) -> list[dict]:
    with owner._lock:
        return [{**row, "pending": list(row["pending"])}
                for row in owner._origin_revocations.values()]


def acknowledge(owner, origin_node_id: str, upload_id: str, content_key: str,
                recipient_node_id: str) -> bool:
    identity = origin_node_id, upload_id, content_key
    with owner._lock:
        row = owner._origin_revocations.get(identity)
        if row is None or recipient_node_id not in row["pending"]:
            return False
        before = list(row["pending"])
        row["pending"] = [peer for peer in before if peer != recipient_node_id]
        if not row["pending"]:
            del owner._origin_revocations[identity]
        try:
            owner._save(strict=True)
        except OSError:
            owner._origin_revocations[identity] = row
            row["pending"] = before
            return False
        return True


def has_peer(owner, origin_node_id: str, upload_id: str, content_key: str) -> bool:
    identity = origin_node_id, upload_id, content_key
    with owner._lock:
        expire(owner)
        return identity in owner._peer_revocations


def revoked_peer_entries(owner) -> list[dict]:
    """Return local peer copies still owed cleanup by a durable tombstone."""
    with owner._lock:
        return [dict(entry) for entry in owner._entries.values()
                if entry.get("peer_received") is True
                and (entry.get("origin_node_id"), entry.get("origin_upload_id"),
                     entry.get("source_digest")) in owner._peer_revocations]


def expire(owner) -> None:
    cutoff = owner._clock() - PEER_TTL
    retained = {(entry.get("origin_node_id"), entry.get("origin_upload_id"),
                 entry.get("source_digest"))
                for entry in owner._entries.values() if entry.get("peer_received") is True}
    expired = [identity for identity, row in owner._peer_revocations.items()
               if row["received_at"] <= cutoff and identity not in retained]
    if expired:
        for identity in expired:
            del owner._peer_revocations[identity]
        owner._save()
