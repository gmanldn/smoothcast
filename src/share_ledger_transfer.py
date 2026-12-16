"""Transfer-specific ledger operations kept out of the room history core."""
from __future__ import annotations

import re
import secrets

import share_ledger_revocations
import share_ledger_text as ledger


def clean_fields(row: dict, upload_id: str) -> dict:
    """Sanitize transfer metadata while preserving pre-transfer ledger entries."""
    digest = row.get("source_digest")
    stat = row.get("verified_stat")
    recipients = row.get("issued_to")
    origin_node, origin_upload = row.get("origin_node_id"), row.get("origin_upload_id")
    issued_to = sorted({node for node in recipients
                        if isinstance(node, str) and re.fullmatch(r"[0-9a-f]{32}", node)})[:64] \
        if isinstance(recipients, list) else []
    return {
        "storage_only": row.get("storage_only") is True,
        "source_digest": digest if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) else "",
        "origin_node_id": (origin_node if isinstance(origin_node, str)
                           and re.fullmatch(r"[0-9a-f]{32}", origin_node) else ""),
        "origin_upload_id": (origin_upload if isinstance(origin_upload, str)
                             and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", origin_upload) else ""),
        "storage_upload_id": (ledger._text(row.get("storage_upload_id"), 128)
                              or (upload_id if row.get("state") == "complete"
                                  and row.get("storage_only") is True else "")),
        "peer_received": row.get("peer_received") is True,
        "verified_stat": ([int(value) for value in stat]
                          if isinstance(stat, list) and len(stat) == 3
                          and all(type(value) is int for value in stat) else None),
        "issued_to": issued_to,
    }


def record_recipient(owner, upload_id: str, node_id: str) -> bool:
    """Durably remember a node before issuing it a room-media source ticket.

    A ticket can produce a complete copy even if the transfer acknowledgement
    is lost, so recipients are conservatively retained until revocation ack.
    """
    if not isinstance(node_id, str) or re.fullmatch(r"[0-9a-f]{32}", node_id) is None:
        return False
    with owner._lock:
        entry = owner._entries.get(upload_id)
        if (entry is None or not entry["storage_only"]
                or entry["state"] not in {"complete", "not_local"}):
            return False
        issued = entry.setdefault("issued_to", [])
        if node_id in issued:
            return True
        if len(issued) >= 64:
            return False
        entry["issued_to"] = sorted([*issued, node_id])
        try:
            owner._save(strict=True)
        except OSError:
            entry["issued_to"] = issued
            return False
        return True


def load_tokens(owner, rows: object) -> None:
    """Load only bounded bearer mappings to known entries."""
    for token, upload_id in (rows.items() if isinstance(rows, dict) else ()):
        if (isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
                and isinstance(upload_id, str) and upload_id in owner._entries):
            owner._share_tokens[token] = upload_id


def prune_tokens(owner) -> None:
    """Drop links to rolled-off entries so token storage stays bounded."""
    live = owner._entries.keys()
    owner._share_tokens = {token: upload_id for token, upload_id in owner._share_tokens.items()
                           if upload_id in live}


def note_peer_complete(owner, upload_id: str, verified_stat: tuple[int, int, int],
                       origin_node_id: str = "", origin_upload_id: str = "") -> bool:
    """Record a peer SHA-verified file and its cheap mutation identity."""
    if (not isinstance(verified_stat, tuple) or len(verified_stat) != 3
            or any(type(value) is not int or value < 0 for value in verified_stat)):
        raise ValueError("invalid verified file identity")
    with owner._lock:
        entry = owner._entries.get(upload_id)
        if (entry is None or not entry["storage_only"] or not entry["source_digest"]
                or entry.get("origin_node_id") != origin_node_id
                or entry.get("origin_upload_id") != origin_upload_id
                or not origin_node_id or not origin_upload_id
                or share_ledger_revocations.has_peer(owner, origin_node_id, origin_upload_id,
                                                     entry["source_digest"])):
            return False
        entry["peer_received"] = True
        entry["verified_stat"] = list(verified_stat)
        entry["state"], entry["updated_at"] = "complete", owner._clock()
        owner._save(strict=True)
        return True


def note_not_local(owner, name: str, size: int, digest: str,
                   contributor: object = "", participant: object = "") -> str:
    """Persist a source identity without storing the file bytes."""
    if (not isinstance(name, str) or not name or type(size) is not int or size <= 0
            or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
        raise ValueError("invalid not-local source")
    upload_id, now = secrets.token_urlsafe(24), owner._clock()
    with owner._lock:
        owner._entries[upload_id] = {
            "upload_id": upload_id, "name": ledger._text(name, ledger.MAX_NAME), "size": size,
            "state": "not_local", "contributor": ledger._text(contributor, ledger.MAX_PERSON),
            "participant": ledger._text(participant, 128), "storage_only": True,
            "source_digest": digest, "started_at": now, "updated_at": now,
            "storage_upload_id": "", "peer_received": False, "verified_stat": None,
            "asked_by": "", "asked_at": 0.0}
        owner._save(strict=True)
    return upload_id


def fulfill_not_local(owner, public_id: str, storage_upload_id: str, name: str,
                      size: int, digest: str, participant: str) -> str | None:
    """Attach a reselected verified upload to its original share entry."""
    if (not isinstance(storage_upload_id, str) or not storage_upload_id
            or len(storage_upload_id) > 128 or type(size) is not int or size <= 0
            or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
        return None
    safe_name = ledger._text(name, ledger.MAX_NAME)
    if not safe_name:
        return None
    with owner._lock:
        entry = next((e for e in owner._entries.values()
                      if ledger.entry_id(e["upload_id"]) == public_id), None)
        if (entry is None or entry["state"] != "not_local" or not entry["storage_only"]
                or not participant or entry["participant"] != participant):
            return None
        previous = dict(entry)
        upload_entry = owner._entries.pop(storage_upload_id, None)
        entry.update(name=safe_name, size=size, state="complete", storage_upload_id=storage_upload_id,
                     source_digest=digest, updated_at=owner._clock())
        try:
            owner._save(strict=True)
        except OSError:
            owner._entries[entry["upload_id"]] = previous
            if upload_entry is not None:
                owner._entries[storage_upload_id] = upload_entry
            return None
        return entry["upload_id"]


def update_not_local(owner, public_id: str, name: str, size: int,
                     digest: str, participant: str) -> str | None:
    """Update a placeholder identity after its owner reselects the source."""
    if (not isinstance(name, str) or not ledger._text(name, ledger.MAX_NAME)
            or type(size) is not int or size <= 0
            or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
        return None
    with owner._lock:
        entry = next((e for e in owner._entries.values()
                      if ledger.entry_id(e["upload_id"]) == public_id), None)
        if (entry is None or entry["state"] != "not_local" or not entry["storage_only"]
                or not participant or entry["participant"] != participant):
            return None
        previous = dict(entry)
        entry.update(name=ledger._text(name, ledger.MAX_NAME), size=size, source_digest=digest,
                     updated_at=owner._clock())
        try:
            owner._save(strict=True)
        except OSError:
            owner._entries[entry["upload_id"]] = previous
            return None
        return entry["upload_id"]


def share_token(owner, upload_id: str) -> str:
    """Return a durable, unguessable bearer token for a completed pool entry."""
    with owner._lock:
        if upload_id not in owner._entries or owner._entries[upload_id]["state"] not in {"complete", "not_local"}:
            raise ValueError("only a committed pool entry can be shared")
        found = next((token for token, value in owner._share_tokens.items() if value == upload_id), None)
        token = found or secrets.token_urlsafe(32)
        owner._share_tokens[token] = upload_id
        try:
            owner._save(strict=True)
        except OSError:
            if found is None:
                owner._share_tokens.pop(token, None)
            raise
        return token


def resolve_share(owner, token: str) -> str | None:
    """Resolve only an exact bearer token; public callers never see the upload id."""
    if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None:
        return None
    with owner._lock:
        upload_id = owner._share_tokens.get(token)
        entry = owner._entries.get(upload_id) if upload_id else None
        return upload_id if entry is not None and entry["state"] in {"complete", "not_local"} else None
