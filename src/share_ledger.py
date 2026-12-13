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

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Callable

import store

VERSION = 1
MAX_ENTRIES = 500
MAX_WANTS = 200
MAX_NAME = 255
MAX_PERSON = 48
STATES = ("receiving", "complete", "incomplete", "not_local")
FILE_NAME = ".share-ledger.json"


def entry_id(upload_id: str) -> str:
    """Opaque public id; the upload handle itself is a bearer-style secret."""
    return hashlib.sha256(f"share:{upload_id}".encode("utf-8")).hexdigest()[:20]


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ord(ch) >= 32)[:limit].strip()


class ShareLedger:
    """One JSON file under the upload root, written atomically with mode 0600."""

    def __init__(self, root: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(root) / FILE_NAME
        self._clock = clock
        self._lock = threading.RLock()
        self._entries: dict[str, dict] = {}
        self._wants: dict[str, dict] = {}
        self._share_tokens: dict[str, str] = {}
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
        shares = raw.get("shares")
        for token, upload_id in (shares.items() if isinstance(shares, dict) else ()):
            if (isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
                    and isinstance(upload_id, str) and upload_id in self._entries):
                self._share_tokens[token] = upload_id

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
        return {"upload_id": upload_id, "name": name, "size": size, "state": state,
                "contributor": _text(row.get("contributor"), MAX_PERSON),
                "participant": _text(row.get("participant"), 128),
                "storage_only": row.get("storage_only") is True,
                "source_digest": (row.get("source_digest") if isinstance(row.get("source_digest"), str)
                                  and re.fullmatch(r"[0-9a-f]{64}", row["source_digest"]) else ""),
                "storage_upload_id": (_text(row.get("storage_upload_id"), 128)
                                      or (upload_id if row.get("state") == "complete"
                                          and row.get("storage_only") is True else "")),
                "peer_received": row.get("peer_received") is True,
                "verified_stat": ([int(value) for value in row["verified_stat"]]
                                  if isinstance(row.get("verified_stat"), list)
                                  and len(row["verified_stat"]) == 3
                                  and all(type(value) is int for value in row["verified_stat"])
                                  else None),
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
        live_uploads = self._entries.keys()
        self._share_tokens = {token: upload_id for token, upload_id in self._share_tokens.items()
                              if upload_id in live_uploads}
        if len(self._wants) > MAX_WANTS:
            keep = sorted(self._wants.items(), key=lambda kv: kv[1]["at"])[-MAX_WANTS:]
            self._wants = dict(keep)
        raw = json.dumps({"version": VERSION, "entries": entries, "wants": self._wants,
                          "shares": self._share_tokens},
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
                "storage_upload_id": upload_id if storage_only else "",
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
        if (not isinstance(verified_stat, tuple) or len(verified_stat) != 3
                or any(type(value) is not int or value < 0 for value in verified_stat)):
            raise ValueError("invalid verified file identity")
        with self._lock:
            entry = self._entries.get(upload_id)
            if entry is None or not entry["storage_only"] or not entry["source_digest"]:
                return
            entry["peer_received"] = True
            entry["verified_stat"] = list(verified_stat)
            entry["state"], entry["updated_at"] = "complete", self._clock()
            self._save(strict=True)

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
        if (not isinstance(name, str) or not name or type(size) is not int or size <= 0
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            raise ValueError("invalid not-local source")
        upload_id = secrets.token_urlsafe(24)
        now = self._clock()
        with self._lock:
            self._entries[upload_id] = {
                "upload_id": upload_id, "name": _text(name, MAX_NAME), "size": size,
                "state": "not_local", "contributor": _text(contributor, MAX_PERSON),
                "participant": _text(participant, 128), "storage_only": True,
                "source_digest": digest, "started_at": now, "updated_at": now,
                "storage_upload_id": "",
                "peer_received": False, "verified_stat": None,
                "asked_by": "", "asked_at": 0.0}
            self._save(strict=True)
        return upload_id

    def fulfill_not_local(self, public_id: str, storage_upload_id: str, name: str,
                          size: int, digest: str, participant: str) -> str | None:
        """Attach a reselected, verified upload to its original share entry.

        The opaque entry id and existing bearer URL stay stable; only its
        verified storage reference and source identity are replaced.
        """
        if (not isinstance(storage_upload_id, str) or not storage_upload_id
                or len(storage_upload_id) > 128 or type(size) is not int or size <= 0
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            return None
        safe_name = _text(name, MAX_NAME)
        if not safe_name:
            return None
        with self._lock:
            entry = next((e for e in self._entries.values()
                          if entry_id(e["upload_id"]) == public_id), None)
            if (entry is None or entry["state"] != "not_local" or not entry["storage_only"]
                    or not participant or entry["participant"] != participant):
                return None
            previous = dict(entry)
            upload_entry = self._entries.pop(storage_upload_id, None)
            entry.update(name=safe_name, size=size, state="complete",
                         storage_upload_id=storage_upload_id, source_digest=digest,
                         updated_at=self._clock())
            try:
                self._save(strict=True)
            except OSError:
                self._entries[entry["upload_id"]] = previous
                if upload_entry is not None:
                    self._entries[storage_upload_id] = upload_entry
                return None
            return entry["upload_id"]

    def update_not_local(self, public_id: str, name: str, size: int, digest: str,
                         participant: str) -> str | None:
        """Update the original placeholder identity after a source is reselected."""
        if (not isinstance(name, str) or not _text(name, MAX_NAME)
                or type(size) is not int or size <= 0
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            return None
        with self._lock:
            entry = next((e for e in self._entries.values()
                          if entry_id(e["upload_id"]) == public_id), None)
            if (entry is None or entry["state"] != "not_local" or not entry["storage_only"]
                    or not participant or entry["participant"] != participant):
                return None
            previous = dict(entry)
            entry.update(name=_text(name, MAX_NAME), size=size, source_digest=digest,
                         updated_at=self._clock())
            try:
                self._save(strict=True)
            except OSError:
                self._entries[entry["upload_id"]] = previous
                return None
            return entry["upload_id"]

    # -- asks ---------------------------------------------------------------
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
        with self._lock:
            if upload_id not in self._entries or self._entries[upload_id]["state"] not in {"complete", "not_local"}:
                raise ValueError("only a committed pool entry can be shared")
            found = next((token for token, value in self._share_tokens.items()
                          if value == upload_id), None)
            token = found or secrets.token_urlsafe(32)
            self._share_tokens[token] = upload_id
            try:
                self._save(strict=True)
            except OSError:
                if found is None:
                    self._share_tokens.pop(token, None)
                raise
            return token

    def resolve_share(self, token: str) -> str | None:
        """Resolve only an exact bearer token; public callers never see its upload id."""
        if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None:
            return None
        with self._lock:
            upload_id = self._share_tokens.get(token)
            entry = self._entries.get(upload_id) if upload_id else None
            return upload_id if entry is not None and entry["state"] in {"complete", "not_local"} else None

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
