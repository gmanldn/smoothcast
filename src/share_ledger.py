"""Private, bounded record of media people shared with this room (#2093). GTK-free.

The upload manager forgets a transfer once it is delivered, expired or cancelled.
The Media pane needs a longer memory: what arrived before (to play again), what
somebody tried to send but never finished, and who it came from so the room can
ask for it again. This ledger keeps only display facts (name, size, contributor
name, participant id) plus the private upload id needed to find the file. The
upload id never leaves this module's callers as a public field; ``public`` rows
carry an opaque entry id instead.

``wants`` remember shared-library items somebody asked for while their computer
was away. Nothing here downloads, queues or plays media.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Callable

import store
from share_ledger_text import MAX_NAME, MAX_PERSON, _text, entry_id

VERSION = 1
MAX_ENTRIES = 500
MAX_WANTS = 200
MAX_REVOCATIONS = 1024
MAX_REVOCATION_RECIPIENTS = 64
PEER_REVOCATION_TTL = 30 * 86400
STATES = ("receiving", "complete", "incomplete", "not_local")
FILE_NAME = ".share-ledger.json"


class ShareLedger:
    """One JSON file under the upload root, written atomically with mode 0600."""

    def __init__(self, root: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(root) / FILE_NAME
        self._clock = clock
        self._lock = threading.RLock()
        self._entries: dict[str, dict] = {}
        self._wants: dict[str, dict] = {}
        self._share_tokens: dict[str, str] = {}
        self._origin_revocations: dict[tuple[str, str, str], dict] = {}
        self._peer_revocations: dict[tuple[str, str, str], dict] = {}
        self._load()

    # -- persistence ------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError):
            # Keep the unreadable file for inspection instead of overwriting it.
            store.quarantine(self.path, ".bad")
            return
        if not isinstance(raw, dict) or raw.get("version") != VERSION:
            return
        rows = raw.get("entries")
        for row in rows if isinstance(rows, list) else ():
            clean = self._clean_entry(row)
            if clean is not None:
                # A transfer still "receiving" belongs to a previous process.
                # If it resumes and finishes, note_complete corrects it.
                if clean["state"] == "receiving":
                    clean["state"] = "incomplete"
                self._entries[clean["upload_id"]] = clean
        wants = raw.get("wants")
        for key, row in (wants.items() if isinstance(wants, dict) else ()):
            clean_want = self._clean_want(key, row)
            if clean_want is not None:
                self._wants[key] = clean_want
        import share_ledger_transfer
        share_ledger_transfer.load_tokens(self, raw.get("shares"))
        self._load_revocations(raw)

    def _load_revocations(self, raw: dict) -> None:
        for row in raw.get("origin_revocations", []) if isinstance(raw.get("origin_revocations"), list) else ():
            clean = self._clean_revocation(row, origin=True)
            if clean is not None:
                key = (clean["origin_node_id"], clean["upload_id"], clean["content_key"])
                self._origin_revocations[key] = clean
        for row in raw.get("peer_revocations", []) if isinstance(raw.get("peer_revocations"), list) else ():
            clean = self._clean_revocation(row, origin=False)
            if clean is not None:
                key = (clean["origin_node_id"], clean["upload_id"], clean["content_key"])
                if clean["received_at"] + PEER_REVOCATION_TTL > self._clock():
                    self._peer_revocations[key] = clean
        self._origin_revocations = dict(list(self._origin_revocations.items())[-MAX_REVOCATIONS:])
        self._peer_revocations = dict(list(self._peer_revocations.items())[-MAX_REVOCATIONS:])

    @staticmethod
    def _clean_revocation(row: object, *, origin: bool) -> dict | None:
        if not isinstance(row, dict):
            return None
        node, upload, digest = row.get("origin_node_id"), row.get("upload_id"), row.get("content_key")
        if (not isinstance(node, str) or re.fullmatch(r"[0-9a-f]{32}", node) is None
                or not isinstance(upload, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", upload) is None
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            return None
        stamp = row.get("created_at" if origin else "received_at")
        if not isinstance(stamp, (int, float)) or stamp < 0:
            return None
        result = {"origin_node_id": node, "upload_id": upload, "content_key": digest,
                  "created_at" if origin else "received_at": float(stamp)}
        if origin:
            peers = row.get("pending")
            clean = sorted({peer for peer in peers if isinstance(peer, str)
                            and re.fullmatch(r"[0-9a-f]{32}", peer)})[:MAX_REVOCATION_RECIPIENTS] \
                if isinstance(peers, list) else None
            if clean is None or len(peers) > MAX_REVOCATION_RECIPIENTS:
                return None
            result["pending"] = clean
        return result

    @staticmethod
    def _clean_entry(row: object) -> dict | None:
        if not isinstance(row, dict):
            return None
        upload_id, name = row.get("upload_id"), _text(row.get("name"), MAX_NAME)
        size, state = row.get("size"), row.get("state")
        if (not isinstance(upload_id, str) or not upload_id or len(upload_id) > 128
                or not name or type(size) is not int or size < 0 or state not in STATES):
            return None
        def stamp(key: str) -> float:
            value = row.get(key)
            return float(value) if isinstance(value, (int, float)) and value >= 0 else 0.0
        import share_ledger_transfer
        return {"upload_id": upload_id, "name": name, "size": size, "state": state,
                "contributor": _text(row.get("contributor"), MAX_PERSON),
                "participant": _text(row.get("participant"), 128),
                **share_ledger_transfer.clean_fields(row, upload_id),
                "started_at": stamp("started_at"), "updated_at": stamp("updated_at"),
                "asked_by": _text(row.get("asked_by"), MAX_PERSON), "asked_at": stamp("asked_at")}

    @staticmethod
    def _clean_want(key: object, row: object) -> dict | None:
        if not isinstance(key, str) or not key or len(key) > 128 or not isinstance(row, dict):
            return None
        name = _text(row.get("name"), MAX_NAME)
        if not name:
            return None
        at = row.get("at")
        return {"name": name, "origin": _text(row.get("origin"), 128),
                "origin_name": _text(row.get("origin_name"), MAX_PERSON),
                "by": _text(row.get("by"), MAX_PERSON),
                "at": float(at) if isinstance(at, (int, float)) and at >= 0 else 0.0}

    def _save(self, *, strict: bool = False) -> None:
        """Caller holds the lock. A failed write keeps the in-memory record."""
        entries = sorted(self._entries.values(), key=lambda e: e["updated_at"])[-MAX_ENTRIES:]
        self._entries = {e["upload_id"]: e for e in entries}
        # Bearer links are useful only while their entry exists. Keep the token
        # index bounded with the ledger and revoke links when old entries roll off.
        import share_ledger_transfer
        share_ledger_transfer.prune_tokens(self)
        if len(self._wants) > MAX_WANTS:
            keep = sorted(self._wants.items(), key=lambda kv: kv[1]["at"])[-MAX_WANTS:]
            self._wants = dict(keep)
        raw = json.dumps({"version": VERSION, "entries": entries, "wants": self._wants,
                          "shares": self._share_tokens,
                          "origin_revocations": list(self._origin_revocations.values()),
                          "peer_revocations": list(self._peer_revocations.values())},
                         separators=(",", ":")).encode("utf-8")
        try:
            store.replace_bytes(self.path, raw, durable=True)
            if strict and os.name != "nt":
                fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except OSError:
            if strict:
                raise
            pass  # History is a convenience; never fail an upload over it.

    # -- upload lifecycle ---------------------------------------------------
    def note_started(self, upload_id: str, name: object, size: object,
                     contributor: object = "", participant: object = "", *,
                     storage_only: bool = False, source_digest: str = "") -> None:
        clean_name = _text(name, MAX_NAME)
        if not isinstance(upload_id, str) or not upload_id or not clean_name:
            return
        now = self._clock()
        with self._lock:
            self._entries[upload_id] = {
                "upload_id": upload_id, "name": clean_name,
                "size": size if type(size) is int and size >= 0 else 0,
                "state": "receiving", "contributor": _text(contributor, MAX_PERSON),
                "participant": _text(participant, 128),
                "storage_only": bool(storage_only),
                "source_digest": source_digest if re.fullmatch(r"[0-9a-f]{64}", source_digest or "") else "",
                "storage_upload_id": upload_id if storage_only else "", "issued_to": [],
                "peer_received": False, "verified_stat": None,
                "started_at": now, "updated_at": now, "asked_by": "", "asked_at": 0.0}
            self._save()

    def _set_state(self, upload_id: str, state: str) -> None:
        with self._lock:
            entry = self._entries.get(upload_id)
            if entry is None or entry["state"] == state:
                return
            entry["state"], entry["updated_at"] = state, self._clock()
            if state == "complete":
                entry["asked_by"], entry["asked_at"] = "", 0.0
                # A fresh copy answers every earlier ask for the same file.
                for other in self._entries.values():
                    if (other is not entry and other["asked_by"]
                            and (other["name"], other["size"]) == (entry["name"], entry["size"])):
                        other["asked_by"], other["asked_at"] = "", 0.0
            self._save()

    def note_complete(self, upload_id: str) -> None:
        self._set_state(upload_id, "complete")

    def note_peer_complete(self, upload_id: str, verified_stat: tuple[int, int, int]) -> None:
        """Record a peer SHA-verified file and its cheap mutation identity."""
        import share_ledger_transfer
        share_ledger_transfer.note_peer_complete(self, upload_id, verified_stat)

    def note_stopped(self, upload_id: str) -> None:
        """Cancelled or abandoned before every byte arrived."""
        with self._lock:
            entry = self._entries.get(upload_id)
            if entry is None or entry["state"] == "complete":
                return
        self._set_state(upload_id, "incomplete")

    def note_not_local(self, name: str, size: int, digest: str,
                       contributor: object = "", participant: object = "") -> str:
        """Persist a source identity without storing the file bytes."""
        import share_ledger_transfer
        return share_ledger_transfer.note_not_local(self, name, size, digest, contributor, participant)

    def fulfill_not_local(self, public_id: str, storage_upload_id: str, name: str,
                          size: int, digest: str, participant: str) -> str | None:
        """Attach a reselected verified upload to its original share entry."""
        import share_ledger_transfer
        return share_ledger_transfer.fulfill_not_local(
            self, public_id, storage_upload_id, name, size, digest, participant)

    def update_not_local(self, public_id: str, name: str, size: int, digest: str,
                         participant: str) -> str | None:
        """Update the placeholder identity after its owner reselects the source."""
        import share_ledger_transfer
        return share_ledger_transfer.update_not_local(self, public_id, name, size, digest, participant)

    def ask(self, public_id: str, by: object) -> dict | None:
        """Record that ``by`` would like this file sent again. Returns the entry."""
        with self._lock:
            entry = next((e for e in self._entries.values()
                          if entry_id(e["upload_id"]) == public_id), None)
            if entry is None:
                return None
            entry["asked_by"] = _text(by, MAX_PERSON) or "Someone"
            entry["asked_at"] = self._clock()
            self._save()
            return dict(entry)

    def dismiss(self, public_id: str, participant: str) -> bool:
        """Only the person who was asked may decline the ask."""
        with self._lock:
            entry = next((e for e in self._entries.values()
                          if entry_id(e["upload_id"]) == public_id), None)
            if (entry is None or not participant or entry["participant"] != participant
                    or not entry["asked_by"]):
                return False
            entry["asked_by"], entry["asked_at"] = "", 0.0
            self._save()
            return True

    def remove(self, public_id: str) -> bool:
        """Persist removal for the whole room, not just the original contributor."""
        with self._lock:
            entry = next((e for e in self._entries.values()
                          if entry_id(e["upload_id"]) == public_id), None)
            if entry is None:
                return False
            del self._entries[entry["upload_id"]]
            removed = {token: upload for token, upload in self._share_tokens.items()
                       if upload == entry["upload_id"]}
            for token in removed:
                del self._share_tokens[token]
            try:
                self._save(strict=True)
            except OSError:
                self._entries[entry["upload_id"]] = entry
                self._share_tokens.update(removed)
                raise
            return True

    def share_token(self, upload_id: str) -> str:
        """Return a durable, unguessable bearer token for one completed pool entry."""
        import share_ledger_transfer
        return share_ledger_transfer.share_token(self, upload_id)

    def record_share_recipient(self, upload_id: str, node_id: str) -> bool:
        """Persist a potential recipient before issuing a room-media ticket."""
        import share_ledger_transfer
        return share_ledger_transfer.record_recipient(self, upload_id, node_id)

    def remove_with_revocation(self, public_id: str, origin_node_id: str,
                               content_key: str) -> list[str] | None:
        """Atomically unpublish a source row and persist its peer revocation outbox."""
        if (not isinstance(origin_node_id, str) or re.fullmatch(r"[0-9a-f]{32}", origin_node_id) is None
                or not isinstance(content_key, str) or re.fullmatch(r"[0-9a-f]{64}", content_key) is None):
            return None
        with self._lock:
            entry = next((e for e in self._entries.values()
                          if entry_id(e["upload_id"]) == public_id), None)
            if entry is None or entry.get("source_digest") != content_key:
                return None
            pending = entry.get("issued_to", [])
            if (not isinstance(pending, list) or len(pending) > MAX_REVOCATION_RECIPIENTS
                    or any(not isinstance(peer, str) or re.fullmatch(r"[0-9a-f]{32}", peer) is None
                           for peer in pending)):
                return None
            key = (origin_node_id, entry["upload_id"], content_key)
            created = self._origin_revocations.get(key)
            if created is None and pending and len(self._origin_revocations) >= MAX_REVOCATIONS:
                return None
            previous_entry = entry
            del self._entries[entry["upload_id"]]
            removed_tokens = {token: upload for token, upload in self._share_tokens.items()
                              if upload == entry["upload_id"]}
            for token in removed_tokens:
                del self._share_tokens[token]
            if created is None and pending:
                self._origin_revocations[key] = {
                    "origin_node_id": origin_node_id, "upload_id": entry["upload_id"],
                    "content_key": content_key, "created_at": self._clock(),
                    "pending": sorted(set(pending))}
            try:
                self._save(strict=True)
            except OSError:
                self._entries[entry["upload_id"]] = previous_entry
                self._share_tokens.update(removed_tokens)
                if created is None:
                    self._origin_revocations.pop(key, None)
                raise
            return sorted(set(pending))

    def accept_peer_revocation(self, origin_node_id: str, upload_id: str,
                               content_key: str) -> bool:
        """Persist one bounded identity tombstone before acknowledging its RPC."""
        row = self._clean_revocation({"origin_node_id": origin_node_id, "upload_id": upload_id,
                                      "content_key": content_key, "received_at": self._clock()},
                                     origin=False)
        if row is None:
            return False
        key = (origin_node_id, upload_id, content_key)
        with self._lock:
            self._expire_peer_revocations_locked()
            if key in self._peer_revocations:
                return True
            if len(self._peer_revocations) >= MAX_REVOCATIONS:
                return False
            self._peer_revocations[key] = row
            try:
                self._save(strict=True)
            except OSError:
                self._peer_revocations.pop(key, None)
                return False
            return True

    def pending_revocations(self, recipient_node_id: str) -> list[dict]:
        if not isinstance(recipient_node_id, str) or re.fullmatch(r"[0-9a-f]{32}", recipient_node_id) is None:
            return []
        with self._lock:
            return [{**row, "pending": list(row["pending"])}
                    for row in self._origin_revocations.values()
                    if recipient_node_id in row["pending"]]

    def acknowledge_revocation(self, origin_node_id: str, upload_id: str,
                               content_key: str, recipient_node_id: str) -> bool:
        key = (origin_node_id, upload_id, content_key)
        with self._lock:
            row = self._origin_revocations.get(key)
            if row is None or recipient_node_id not in row["pending"]:
                return False
            previous = list(row["pending"])
            row["pending"] = [peer for peer in previous if peer != recipient_node_id]
            if not row["pending"]:
                del self._origin_revocations[key]
            try:
                self._save(strict=True)
            except OSError:
                if row["pending"]:
                    row["pending"] = previous
                else:
                    self._origin_revocations[key] = row
                    row["pending"] = previous
                return False
            return True

    def has_peer_revocation(self, origin_node_id: str, upload_id: str, content_key: str) -> bool:
        with self._lock:
            self._expire_peer_revocations_locked()
            return (origin_node_id, upload_id, content_key) in self._peer_revocations

    def _expire_peer_revocations_locked(self) -> None:
        cutoff = self._clock() - PEER_REVOCATION_TTL
        expired = [key for key, row in self._peer_revocations.items()
                   if row["received_at"] <= cutoff]
        if expired:
            for key in expired:
                del self._peer_revocations[key]
            self._save()

    def resolve_share(self, token: str) -> str | None:
        """Resolve only an exact bearer token; public callers never see the upload id."""
        import share_ledger_transfer
        return share_ledger_transfer.resolve_share(self, token)

    def want(self, key: str, name: object, origin: object, origin_name: object, by: object) -> bool:
        clean = self._clean_want(key, {"name": name, "origin": origin, "origin_name": origin_name,
                                       "by": by, "at": self._clock()})
        if clean is None:
            return False
        with self._lock:
            self._wants[key] = clean
            self._save()
        return True

    def unwant(self, key: str) -> None:
        with self._lock:
            if self._wants.pop(key, None) is not None:
                self._save()

    # -- reads --------------------------------------------------------------
    def entries(self) -> list[dict]:
        """Detached rows, newest first. Includes the private upload id."""
        with self._lock:
            rows = [dict(e) for e in self._entries.values()]
        rows.sort(key=lambda e: e["updated_at"], reverse=True)
        return rows

    def wants(self) -> dict[str, dict]:
        with self._lock:
            return {key: dict(row) for key, row in self._wants.items()}
