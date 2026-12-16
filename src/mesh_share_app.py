"""Portal-side owner for issuing direct Smart Share peer tickets."""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
from pathlib import Path
from urllib.parse import urlsplit

import mesh_acquisition_transfer
import mesh_share_rpc
import mesh_share_transfer
import mesh_share_revocation_delivery
import mesh_model
import portal_upload_identity
import portal_pool
import portal_share_files
import portal_uploads
import task_runtime


class ShareNode:
    def __init__(self, portal_server, bind_ip: str) -> None:
        self.portal_server = portal_server
        self.bind_ip = bind_ip
        self.server = mesh_acquisition_transfer.TransferServer(bind_ip)
        self.sender = mesh_share_transfer.ShareSender(self.server)
        self.worker = mesh_share_rpc.ShareWorker(self.issue, self.revoke, self.revoke_media)
        self.bridge = None
        self._lock = threading.RLock()
        self._tickets: dict[str, tuple[str, str]] = {}  # job -> (recipient node, source share token)
        self._pulls: dict[str, dict] = {}
        self._pull_futures: dict[str, object] = {}
        self._pull_cancel: dict[str, threading.Event] = {}

    def attach(self, bridge) -> None:
        self.bridge = bridge
        bridge.on_member_up = self.dispatch_revocations
        self.portal_server.mesh_share_bridge = bridge
        self.portal_server.mesh_share_node = self

    def prepare_removal(self, public_id: str, entry: dict) -> bool:
        """Persist the revocation outbox before UploadManager unpublishes bytes."""
        ledger = portal_pool.ledger_for(self.portal_server)
        if ledger is None or self.bridge is None:
            return False
        return ledger.remove_with_revocation(
            public_id, self.bridge.local_node_id(), entry.get("source_digest", "")) is not None

    def dispatch_revocations(self, *_args) -> bool:
        return mesh_share_revocation_delivery.schedule(self)

    def issue(self, share_token: str, recipient_node: str, recipient_ip: str) -> dict | None:
        ledger = portal_pool.ledger_for(self.portal_server)
        upload_id = ledger.resolve_share(share_token) if ledger is not None else None
        if upload_id is None or self.portal_server.uploads is None:
            return None
        entry = next((row for row in ledger.entries() if row["upload_id"] == upload_id), None)
        if entry is None or not entry.get("storage_only"):
            return None
        if self.bridge is None:
            return None
        origin_node_id = self.bridge.local_node_id()
        content_key = entry.get("source_digest")
        if (not isinstance(origin_node_id, str) or not isinstance(content_key, str)
                or re.fullmatch(r"[0-9a-f]{32}", origin_node_id) is None
                or re.fullmatch(r"[0-9a-f]{64}", content_key) is None):
            return None
        if entry.get("origin_node_id") and ledger.has_peer_revocation(
                entry["origin_node_id"], entry["origin_upload_id"], content_key):
            return None
        # The source records the potential recipient before it exposes a
        # ticket. If transfer completion is lost, revocation still reaches it.
        if not ledger.record_share_recipient(upload_id, recipient_node):
            return None
        job = hashlib.sha256((recipient_node + ":" + share_token).encode()).hexdigest()[:32]
        if entry.get("state") == "not_local":
            sources = getattr(self.portal_server, "_smart_share_sources", {})
            source = sources.get(upload_id)
            if source is None or not hasattr(self.portal_server, "browser_ranges"):
                return None
            owner_key, source_id = source
            session = self.portal_server.browser_ranges.get(owner_key, source_id)
            digest = content_key
            if (session is None or not isinstance(digest, str) or len(digest) != 64
                    or not session.is_serving(within=2.0)):
                return None
            try:
                ticket = self.sender.issue_source(job, session, entry["size"], digest,
                                                  recipient_node, recipient_ip)
            except mesh_share_transfer.ShareTransferError:
                return None
            with self._lock:
                self._tickets[job] = (recipient_node, share_token)
            return {**ticket, "name": entry["name"], "origin_upload_id": upload_id,
                    "content_key": digest}
        if entry.get("state") != "complete":
            return None
        try:
            path, name, size = portal_share_files.verified(self.portal_server, entry)
        except (OSError, portal_uploads.UploadError):
            return None
        storage_id = entry.get("storage_upload_id") or upload_id
        upload_record = getattr(self.portal_server.uploads, "_uploads", {}).get(storage_id)
        digest = content_key or getattr(upload_record, "media_digest", None)
        verified_stat = (tuple(entry["verified_stat"])
                         if entry.get("peer_received") is True and isinstance(entry.get("verified_stat"), list)
                         else getattr(upload_record, "verified_stat", None))
        if (not isinstance(digest, str) or verified_stat is None
                or getattr(upload_record, "media_digest", digest) != digest):
            return None
        try:
            ticket = self.sender.issue(job, path, size, digest, recipient_node, recipient_ip,
                                       verified_stat=verified_stat)
        except (OSError, ValueError, mesh_share_transfer.ShareTransferError):
            return None
        with self._lock:
            self._tickets[job] = (recipient_node, share_token)
        return {**ticket, "name": name, "origin_upload_id": upload_id, "content_key": digest}

    def revoke(self, job: str, recipient_node: str) -> bool:
        with self._lock:
            owner = self._tickets.get(job)
            if owner is None or owner[0] != recipient_node:
                return False
            self._tickets.pop(job, None)
        self.sender.revoke(job)
        return True

    def revoke_media(self, origin_node_id: str, upload_id: str, content_key: str) -> bool:
        """Persist authenticated room-media revocation before acknowledging it."""
        ledger = portal_pool.ledger_for(self.portal_server)
        return ledger is not None and ledger.accept_peer_revocation(
            origin_node_id, upload_id, content_key)

    def browser_ticket(self, upload_id: str, share_token: str, recipient_ip: str) -> dict | None:
        """Serve an owner-held Not local file directly to a LAN browser link."""
        ledger = portal_pool.ledger_for(self.portal_server)
        entry = next((row for row in ledger.entries() if row["upload_id"] == upload_id), None) if ledger else None
        source = getattr(self.portal_server, "_smart_share_sources", {}).get(upload_id)
        registry = getattr(self.portal_server, "browser_ranges", None)
        if (entry is None or entry.get("state") != "not_local" or source is None
                or registry is None):
            return None
        owner_key, source_id = source
        session = registry.get(owner_key, source_id)
        if session is None or not session.serving(within=2.0):
            return None
        digest = entry.get("source_digest")
        if not isinstance(digest, str):
            return None
        job = hashlib.sha256(("browser:" + share_token + ":" + recipient_ip).encode()).hexdigest()[:32]
        try:
            return self.sender.issue_source(job, session, entry["size"], digest,
                                            "0" * 32, recipient_ip)
        except mesh_share_transfer.ShareTransferError:
            return None

    def start_pull(self, source_node: str, share_token: str) -> dict:
        """Request a scoped source ticket, then pull directly in a network worker."""
        bridge = self.bridge
        if bridge is None or self.portal_server.uploads is None:
            raise RuntimeError("Mesh Smart Share is unavailable")
        peer = bridge.member(source_node)
        if peer is None:
            raise RuntimeError("The source computer is offline")
        transfer_id = hashlib.sha256((source_node + ":" + share_token).encode()).hexdigest()[:32]
        job_id = hashlib.sha256((transfer_id + ":pull").encode()).hexdigest()[:24]
        with self._lock:
            existing = self._pulls.get(job_id)
            if existing and existing["state"] in {"receiving", "verifying", "complete"}:
                return dict(existing)
        request = secrets.token_urlsafe(24)
        coordinator = mesh_share_rpc.ShareCoordinator(bridge.send)
        ticket = coordinator.ticket(source_node, share_token, request)
        name, suffix, _audio = portal_uploads._safe_name(ticket.get("name"), allow_other=True)
        local_node_id = bridge.local_node_id()
        if ticket.get("recipient_node") != local_node_id:
            # A reply for another mesh identity cannot become a pool entry here.
            raise RuntimeError("The source ticket belongs to another computer")
        with self._lock:
            active = sum(row["state"] in {"receiving", "verifying"} for row in self._pulls.values())
        if active >= 2:
            coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
            raise RuntimeError("Two peer transfers are already active on this computer")
        upload_root = Path(self.portal_server.uploads.root)
        destination = upload_root / f"{transfer_id}{suffix}"
        part = destination.with_name(destination.name + ".part")
        metadata = part.with_suffix(".json")
        resume = mesh_share_transfer.ShareReceiver._load(
            part, metadata, {"job": ticket["job"], "size": ticket["size"],
                             "sha256": ticket["sha256"]})
        remaining = ticket["size"] - resume["offset"]
        try:
            free = self.portal_server.uploads._disk_usage(upload_root).free
        except OSError as exc:
            coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
            raise RuntimeError("Local storage availability could not be checked") from exc
        reserved = sum(max(0, row.get("size", 0) - row.get("received", 0))
                       for row in self.portal_server.uploads.snapshot()
                       if row.get("phase") != "complete")
        with self._lock:
            reserved += sum(max(0, row.get("size", 0) - row.get("received", 0))
                            for row in self._pulls.values()
                            if row["state"] in {"receiving", "verifying"})
        if free - reserved - remaining < portal_uploads.MIN_FREE_BYTES:
            coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
            raise RuntimeError("There is not enough free storage for this share")
        ledger = portal_pool.ledger_for(self.portal_server)
        if ledger is None:
            raise RuntimeError("The local pool cannot save this transfer")
        local_token = "mesh:" + local_node_id
        origin_upload_id, content_key = ticket["origin_upload_id"], ticket["content_key"]
        if ledger.has_peer_revocation(source_node, origin_upload_id, content_key):
            coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
            raise RuntimeError("This room share has been removed")
        ledger.note_started(transfer_id, name, ticket["size"], "Another computer", local_token,
                            storage_only=True, source_digest=content_key,
                            origin_node_id=source_node, origin_upload_id=origin_upload_id)
        with self._lock:
            state = {"id": job_id, "name": name, "size": ticket["size"], "received": 0,
                     "committed": 0, "state": "receiving", "note": "Connecting to source computer"}
            self._pulls[job_id] = state
            cancelled = threading.Event()
            self._pull_cancel[job_id] = cancelled

        def run(_scope) -> None:
            try:
                receiver = mesh_share_transfer.ShareReceiver(
                    upload_root,
                    on_ack=lambda have, total: self._update_pull(job_id, received=have,
                                                                 committed=have, size=total,
                                                                 state="receiving", note="Durably received"))
                receiver.receive(peer.address, ticket["port"], ticket["job"], ticket["token"],
                                 destination, size=ticket["size"], sha256=ticket["sha256"],
                                 cancelled=cancelled.is_set)
                identity = portal_upload_identity._content_stat(destination)
                if not ledger.note_peer_complete(transfer_id, identity,
                                                 origin_node_id=source_node,
                                                 origin_upload_id=origin_upload_id):
                    destination.unlink(missing_ok=True)
                    ledger.note_stopped(transfer_id)
                    self._update_pull(job_id, state="incomplete",
                                      note="The source removed this room share")
                    return
                ledger.share_token(transfer_id)
                self._update_pull(job_id, received=ticket["size"], committed=ticket["size"],
                                  state="complete", note="Verified and added to this computer's pool")
            except (OSError, mesh_share_transfer.ShareTransferError, portal_uploads.UploadError) as exc:
                ledger.note_stopped(transfer_id)
                self._update_pull(job_id, state="incomplete", note=str(exc)[:160])
            finally:
                with self._lock:
                    self._pull_cancel.pop(job_id, None)
                try:
                    coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
                except (ConnectionError, ValueError):
                    pass  # Source ticket expires automatically if the source went offline.

        scope = task_runtime.shared().scope(deadline=3600.0)
        future = task_runtime.shared().submit("network", scope, run)
        if future is None:
            self.revoke(ticket["job"], local_node_id)
            ledger.note_stopped(transfer_id)
            raise RuntimeError("No background transfer capacity is available")
        with self._lock:
            self._pull_futures[job_id] = future
        return dict(state)

    def start_pull_url(self, share_url: str) -> dict:
        """Discover the source mesh node from a LAN share link and pull it."""
        bridge = self.bridge
        if bridge is None or not isinstance(share_url, str) or len(share_url) > 2048:
            raise RuntimeError("Mesh share links are unavailable")
        try:
            parsed = urlsplit(share_url)
            host = parsed.hostname or ""
            _port = parsed.port
        except ValueError as exc:
            raise ValueError("Invalid share link") from exc
        match = re.fullmatch(r"/share/([A-Za-z0-9_-]{43})", parsed.path)
        if (parsed.scheme != "http" or parsed.username or parsed.password or parsed.query
                or parsed.fragment or not mesh_model.is_lan_address(host) or match is None):
            raise ValueError("Paste a local SmoothCast share link")
        peer = bridge.peer_for_address(host)
        if peer is None:
            raise RuntimeError("The share link's computer is not present in this mesh")
        return self.start_pull(peer.node_id, match.group(1))

    def _update_pull(self, job_id: str, **values) -> None:
        with self._lock:
            state = self._pulls.get(job_id)
            if state is not None:
                state.update(values)

    def pull_status(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._pulls.get(job_id)
            return dict(row) if row is not None else None

    def pause_pull(self, job_id: str) -> bool:
        with self._lock:
            state, cancelled = self._pulls.get(job_id), self._pull_cancel.get(job_id)
            if state is None or state.get("state") != "receiving" or cancelled is None:
                return False
            cancelled.set()
            state["note"] = "Pausing after the current durable chunk"
            return True

    def close(self) -> None:
        self.portal_server.mesh_share_bridge = None
        self.portal_server.mesh_share_node = None
        self.server.close()
        with self._lock:
            jobs = list(self._tickets)
            self._tickets.clear()
        for job in jobs:
            self.sender.revoke(job)
