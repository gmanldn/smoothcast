"""Media pool and network facts for the browser room (#2093). GTK-free.

``/api/pool`` is one read-only document over everything the room knows about:
files in shared libraries on this computer and on peers (online or not), media
people uploaded to this computer before, uploads that never finished, and magnets
from the acquisition journal (#9122). Rows
that cannot be played right now say why and who they came from, so the room can
ask for them again. ``/api/network`` reports this computer's measured link and
which discovered SmoothCast computers have joined the mesh.

Nothing here leaves the host that a room member could not already see: titles,
sizes and display names only. No path, upload handle, session token or address
of another person's device is ever returned.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import mesh_backup
import mesh_upload_cache
import network_conditions
import portal_uploads
import share_ledger
from portal_errors import PortalRequestError

KINDS = ("video", "music", "pictures", "other")
GET_PATHS = {"/api/pool", "/api/network"}
ACTIONS = ("ask", "dismiss", "play", "want", "unwant", "remove")
# Fixed words per journal stage: job errors are never forwarded into the pool.
LINK_STATES = {
    "pending": ("waiting", "Waiting to download"),
    "blocked": ("waiting", "Waiting for a download worker"),
    "resolving": ("downloading", "Looking up the torrent"),
    "downloading": ("downloading", "Downloading to this computer"),
    "verifying": ("downloading", "Checking the download"),
    "queueing": ("downloading", "Adding to Up Next"),
    # "ready" records delivery; _magnet_rows says "gone" when the bytes are no longer here.
    "ready": ("ready", "Downloaded and added to Up Next"),
    "failed": ("failed", "Download failed"),
    "cancelled": ("failed", "Interrupted by a room restart"),
    "delivery_uncertain": ("failed", "Queue delivery not confirmed · check Up Next"),
}


def ledger_for(server) -> share_ledger.ShareLedger | None:
    """The room's share history, created with the upload store it describes."""
    ledger = getattr(server, "share_ledger", None)
    uploads = getattr(server, "uploads", None)
    if ledger is None and uploads is not None and getattr(uploads, "root", None) is not None:
        try:
            ledger = server.share_ledger = share_ledger.ShareLedger(Path(uploads.root))
        except OSError:
            return None
    return ledger


def note_started(server, upload_id: object, token: str, *, storage_only: bool = False) -> None:
    """Remember who began sharing a file. Never raises into the upload path."""
    ledger = ledger_for(server)
    if ledger is None or not isinstance(upload_id, str):
        return
    try:
        summary = server.uploads.by_id(upload_id) or {}
        key = server._session_key(token)
        ledger.note_started(upload_id, summary.get("name"), summary.get("size"),
                            server.session_display_name(key) or "",
                            server.session_participant(token) or "",
                            storage_only=storage_only is True,
                            owner=getattr(server, "session_key_is_host", lambda _key: False)(key) is True)
    except Exception:  # noqa: BLE001 - history is a convenience beside the transfer
        pass


def note_finished(server, upload_id: object, *, complete: bool) -> None:
    ledger = getattr(server, "share_ledger", None)
    if ledger is None or not isinstance(upload_id, str):
        return
    try:
        (ledger.note_complete if complete else ledger.note_stopped)(upload_id)
    except Exception:  # noqa: BLE001 - history is a convenience beside the transfer
        pass


def _stored_path(server, entry: dict) -> Path | None:
    try:
        _name, suffix, _audio = portal_uploads._safe_name(
            entry["name"], allow_other=entry.get("storage_only") is True)
    except portal_uploads.UploadError:
        return None
    storage_id = entry.get("storage_upload_id") or entry["upload_id"]
    path = Path(server.uploads.root) / f"{storage_id}{suffix}"
    return path if path.is_file() else None


def _shared_rows(server, me: str) -> tuple[list[dict], list[dict]]:
    """(pool rows for shared history, asks addressed to this participant)."""
    import photo_slideshow
    ledger = ledger_for(server)
    if ledger is None:
        return [], []
    share_node = getattr(server, "mesh_share_node", None)
    retry_cleanup = getattr(share_node, "retry_revoked_copies", None)
    if callable(retry_cleanup):
        retry_cleanup()
    root = Path(server.uploads.root)
    try:
        people = {p["id"]: p for p in server.room.snapshot().get("participants", [])}
    except (AttributeError, OSError, RuntimeError):
        people = {}
    rows, asks = [], []
    for entry in ledger.entries():
        if (entry.get("origin_node_id") and entry.get("origin_upload_id")
                and ledger.has_peer_revocation(entry["origin_node_id"], entry["origin_upload_id"],
                                               entry.get("source_digest", ""))):
            continue
        try:
            _name, suffix, audio = portal_uploads._safe_name(
                entry["name"], allow_other=entry.get("storage_only") is True)
        except portal_uploads.UploadError:
            continue
        public_id = share_ledger.entry_id(entry["upload_id"])
        if entry["state"] == "receiving" and server.uploads.by_id(entry["upload_id"]) is None:
            # Expired or swept without a cancel: it never finished.
            ledger.note_stopped(entry["upload_id"])
            entry["state"] = "incomplete"
        if entry["state"] == "receiving":
            state, note = "receiving", "Arriving now"
        elif entry["state"] == "incomplete":
            state, note = "incomplete", "Never finished arriving"
        elif entry["state"] == "not_local":
            state, note = "not_local", "Not stored on this computer · reselect the file when its source returns"
        elif (root / f"{entry.get('storage_upload_id') or entry['upload_id']}{suffix}").is_file():
            state, note = "ready", "Uploaded to this computer"
            extra = mesh_upload_cache.row_note(server, entry["upload_id"])
            if extra:
                note += " · " + extra
        else:
            state, note = "gone", "No longer stored on this computer"
        person = people.get(entry["participant"])
        if state == "not_local" and person and person.get("online"):
            note = "Not stored on this computer · original source is online"
        kind = ("pictures" if suffix in photo_slideshow.EXTS else
                "other" if entry.get("storage_only") and suffix not in
                portal_uploads.AUDIO_SUFFIXES | portal_uploads.VIDEO_SUFFIXES else
                "music" if audio else "video")
        rows.append({
            "id": public_id, "source": "shared", "kind": kind,
            "title": entry["name"], "size": entry["size"], "state": state, "note": note,
            "from": entry["contributor"] or "Someone",
            "from_here": bool(person and person.get("online")),
            "mine": bool(me) and entry["participant"] == me,
            "storage_only": entry.get("storage_only") is True,
            "asked_by": entry["asked_by"] if state in ("incomplete", "gone") else "",
            "at": entry["updated_at"],
        })
        if (entry["asked_by"] and state in ("incomplete", "gone")
                and me and entry["participant"] == me):
            asks.append({"id": public_id, "title": entry["name"], "size": entry["size"],
                         "by": entry["asked_by"]})
    return rows, asks


def _magnet_rows(server) -> list[dict]:
    """Journaled magnets, listed like uploads (#9122). Only what room state already shows."""
    jobs = getattr(server, "link_jobs", None)
    if jobs is None:
        return []
    rows: dict[object, dict] = {}
    held = jobs.retained()
    listed = jobs.snapshot()
    live = {job["id"] for job in listed}
    # Finished magnets whose receipt was evicted: listed only while the file is here.
    older = [{"id": ident, "kind": "magnet", "stage": "ready", "title": "", "total": None,
              "catalogue_size": None, "speculative": False, "superseded": False,
              "interrupted": False} for ident in held if ident not in live]
    for job in older + listed:
        if (job["kind"] != "magnet" or job["speculative"] or job["superseded"]
                or (job["stage"] == "cancelled" and not job["interrupted"])):
            continue
        state, note = LINK_STATES[job["stage"]]
        title, size = job["title"], job["total"] or job["catalogue_size"]
        if job["id"] in held:
            title, size = held[job["id"]]
        elif job["stage"] == "ready":
            state, note = "gone", "No longer stored on this computer"
        suffix = Path(title).suffix.casefold()
        # A re-added download is one entry; unnamed jobs cannot be told apart.
        key = job["id"] if title == "BitTorrent media" or size is None else (title, size)
        rows.pop(key, None)
        rows[key] = {
            "id": "magnet-" + job["id"], "source": "magnet",
            "kind": "music" if suffix in portal_uploads.AUDIO_SUFFIXES else "video",
            "title": title, "size": size, "state": state, "note": note,
            "from": "Magnet link",
        }
    return list(rows.values())


def _library_row(item: dict, wants: dict[str, dict]) -> dict:
    copies = item.get("copies") or []
    online = [c for c in copies if c.get("online")]
    names = [c.get("origin_name") or "Another computer" for c in (online or copies)]
    credit = " · ".join(str(part) for part in (item.get("artist"), item.get("album") or item.get("show"))
                        if part)
    want = wants.get(item["id"])
    return {
        "id": item["id"], "source": "library", "kind": item.get("kind") or "other",
        "title": item.get("title") or "Untitled", "size": item.get("size"),
        "duration": item.get("duration"), "credit": credit,
        "state": "ready" if online else "away",
        "note": ("In a shared library" if online else "Its computer is away"),
        "from": ", ".join(dict.fromkeys(names))[:120], "copies": len(copies),
        "local": any(c.get("origin") == "local" for c in copies),
        "wanted_by": want["by"] if want else "",
    }


def document(server, me: str, kind: str, text: str, cursor: int) -> dict:
    """One page of the pool for one category, plus totals and known computers."""
    if kind not in KINDS:
        kind = "video"
    shared, asks = _shared_rows(server, me)
    shared += _magnet_rows(server)
    needle = " ".join(text.split())[:80].casefold()
    counts = dict.fromkeys(KINDS, 0)
    for row in shared:
        counts[row["kind"]] += 1
    browser = getattr(server, "library_browser", None)
    ledger = ledger_for(server)
    wants = ledger.wants() if ledger is not None else {}
    nodes, library, following = [], [], None
    if browser is not None:
        try:
            for origin in browser.libraries().get("origins", []):
                folders = origin.get("folders") or []
                nodes.append({"id": origin.get("id"), "name": origin.get("name") or "Another computer",
                              "online": bool(origin.get("online")),
                              "files": sum(int(f.get("count") or 0) for f in folders),
                              "folders": [str(f.get("label")) for f in folders][:12]})
            if callable(getattr(browser, "pool", None)):
                in_library = kind in ("video", "music")
                page = (browser.pool(kind, cursor, text=text) if in_library
                        else browser.pool(None, 0, 1))
                for found, count in page["counts"].items():
                    counts[found if found in ("video", "music") else "other"] += count
                if in_library:
                    library = [_library_row(item, wants) for item in page["items"]]
                    following = page["next"]
        except Exception:  # noqa: BLE001 - a library fault must not hide upload history
            library, following = [], None
    items = []
    if cursor == 0:
        items = [row for row in shared if row["kind"] == kind
                 and (not needle or needle in row["title"].casefold())]
    return {"ok": True, "kind": kind, "counts": counts, "nodes": nodes,
            "items": items + library, "next": following, "asks": asks,
            "libraries": browser is not None}


def network_document(server) -> dict:
    sampler = getattr(server, "network_sampler", None)
    if sampler is None:
        sampler = server.network_sampler = network_conditions.Sampler()
    link = sampler.sample(str(server.server_address[0]))
    feed = getattr(server, "mesh_feed", None)
    joined_names: set[str] = set()
    joined_ids: set[str] = set()
    if feed is not None:
        try:
            for record in feed._publisher.view.nodes:
                joined_ids.add(str(record.node_id))
                joined_names.add(str(record.name).casefold())
        except AttributeError:
            pass
    directory = getattr(server, "peer_directory", None)
    peers = []
    for peer in (directory.snapshot() if directory is not None else []):
        joined = peer.get("id") in joined_ids or str(peer.get("name", "")).casefold() in joined_names
        peers.append({**peer, "joined": joined if feed is not None else None})
    background = None
    reader = getattr(server, "mesh_background_snapshot", None)
    if feed is not None and callable(reader):
        background = reader()
        if getattr(server, "mesh_feed", None) is not feed:
            background = None
    return {"ok": True, "link": link, "mesh_running": feed is not None,
            "discovery": directory is not None, "peers": peers,
            "background_transfer": background}


def get(handler, path: str) -> bool:
    """Serve an authenticated read. Returns False when the path is not ours."""
    if path not in GET_PATHS:
        return False
    server = handler.server
    if path == "/api/network":
        handler._send(200, network_document(server))
        return True
    query = parse_qs(urlsplit(handler.path).query)
    try:
        cursor = max(0, int((query.get("cursor") or ["0"])[0]))
    except ValueError:
        cursor = 0
    me = server.session_participant(handler._cookie_token()) or ""
    handler._send(200, document(server, me, (query.get("kind") or ["video"])[0],
                                (query.get("q") or [""])[0], cursor))
    return True


def post(handler, body: dict) -> None:
    """Apply one authenticated, CSRF-checked pool action."""
    server = handler.server
    token = handler._cookie_token() or ""
    key = server._session_key(token)
    name = server.session_display_name(key) or "Someone"
    ledger = ledger_for(server)
    action, item_id = body.get("action"), body.get("id")
    if action not in ACTIONS:
        return handler._error(400, "Unknown media pool action.")
    if ledger is None or not isinstance(item_id, str) or not 0 < len(item_id) <= 128:
        return handler._error(404, "That file is not in the room's history.")
    if action in ("want", "unwant"):
        return _want(handler, server, ledger, item_id, name, clear=action == "unwant")
    if action == "ask":
        entry = ledger.ask(item_id, name)
        if entry is None:
            return handler._error(404, "That file is not in the room's history.")
        who = entry["contributor"] or "the person who shared it"
        return handler._send(200, {"ok": True, "message":
                                   f"Asked {who} to send it again. They will see the request in their browser."})
    if action == "dismiss":
        done = ledger.dismiss(item_id, server.session_participant(token) or "")
        return handler._send(200 if done else 404, {"ok": done})
    entry = next((e for e in ledger.entries()
                  if share_ledger.entry_id(e["upload_id"]) == item_id), None)
    if (entry is not None and entry.get("origin_node_id") and entry.get("origin_upload_id")
            and ledger.has_peer_revocation(entry["origin_node_id"], entry["origin_upload_id"],
                                           entry.get("source_digest", ""))):
        return handler._error(404, "That file has been removed from the room.")
    if action == "remove":
        if entry is None:
            return handler._error(404, "That file is not a room upload.")
        if entry["state"] == "receiving":
            return handler._error(409, "This file is still arriving. Try again after the transfer finishes.")
        try:
            stored = _stored_path(server, entry)
            key = mesh_upload_cache.key_of(stored) if stored is not None else None
            storage_id = entry.get("storage_upload_id") or entry["upload_id"]
            share_node = getattr(server, "mesh_share_node", None)
            revocation = bool(entry.get("issued_to"))
            persisted = False

            def persist_revocation() -> None:
                nonlocal persisted
                if share_node is None:
                    owed = mesh_backup.prepare_removal_offline(ledger, item_id, entry)
                else:
                    owed = share_node.prepare_removal(item_id, entry)
                if not owed:
                    raise portal_uploads.UploadError(
                        507, "Could not save the peer-removal record. Retry shortly.")
                persisted = True

            # Peer-received copies are still managed room media. Route their
            # deletion through UploadManager so queue/playback pins and the
            # catalogue's published -> unavailable transition are enforced.
            raw_stat = entry.get("verified_stat")
            verified_stat = (tuple(raw_stat) if entry.get("peer_received") is True
                             and isinstance(raw_stat, list) and len(raw_stat) == 3
                             and all(type(value) is int for value in raw_stat) else None)
            server.uploads.remove_room_media(
                storage_id, entry["name"], before_remove=persist_revocation if revocation else None,
                verified_stat=verified_stat)
            mesh_upload_cache.forget(server, key)  # the cached mesh copy goes with it
            if not persisted:
                ledger.remove(item_id)
            elif share_node is not None:
                share_node.dispatch_revocations()
        except portal_uploads.UploadError as exc:
            return handler._exception_error(exc)
        except OSError:
            return handler._error(507, "Could not save the room removal. Retry shortly.")
        return handler._send(200, {"ok": True, "message": "Removed from the room's Media pane."})
    if entry is None or entry["state"] != "complete" or _stored_path(server, entry) is None:
        return handler._error(404, "That file is not available to play.")
    try:
        # Storage-only documents stay out of playback; verified audio/video
        # can be explicitly added once its bytes are present in the local pool.
        _name, suffix, _audio = portal_uploads._safe_name(entry["name"])
        storage_id = entry.get("storage_upload_id") or entry["upload_id"]
        message = server.dispatch("queue_add", {
            "path": f"{storage_id}{suffix}", "name": entry["name"],
            "_portal_auth_key": key})
    except (PortalRequestError, portal_uploads.UploadError) as exc:
        return handler._exception_error(exc)
    return handler._send(200, {"ok": True, "message": message if isinstance(message, str)
                               else "Added to the queue."})


def _want(handler, server, ledger, key: str, name: str, *, clear: bool) -> None:
    if clear:
        ledger.unwant(key)
        return handler._send(200, {"ok": True})
    browser = getattr(server, "library_browser", None)
    found = None
    if browser is not None and callable(getattr(browser, "known_copy", None)):
        found = browser.known_copy(key)
    if found is None:
        return handler._error(404, "That item is not in a shared library this room knows.")
    ledger.want(key, found["title"], found["origin"], found["origin_name"], name)
    return handler._send(200, {"ok": True, "message":
                               f"Noted. It can be pulled as soon as {found['origin_name'] or 'its computer'} is back."})
