"""Direct Smart Share ticket, peer-pull, and transfer lifecycle methods."""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
from pathlib import Path
from urllib.parse import urlsplit

import mesh_model
import mesh_share_rpc
import mesh_share_transfer
import portal_pool
import portal_upload_identity
import portal_uploads
import task_runtime


class ShareRefused(RuntimeError):
    """Why a transfer cannot start, in words written for the person asking."""


class ShareTransferMixin:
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
            raise ShareRefused("Mesh Smart Share is unavailable")
        peer = bridge.member(source_node)
        if peer is None:
            raise ShareRefused("The source computer is offline")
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
            raise ShareRefused("The source ticket belongs to another computer")
        with self._lock:
            active = sum(row["state"] in {"receiving", "verifying"} for row in self._pulls.values())
        if active >= 2:
            coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
            raise ShareRefused("Two peer transfers are already active on this computer")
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
            raise ShareRefused("Local storage availability could not be checked") from exc
        reserved = sum(max(0, row.get("size", 0) - row.get("received", 0))
                       for row in self.portal_server.uploads.snapshot()
                       if row.get("phase") != "complete")
        with self._lock:
            reserved += sum(max(0, row.get("size", 0) - row.get("received", 0))
                            for row in self._pulls.values()
                            if row["state"] in {"receiving", "verifying"})
        if free - reserved - remaining < portal_uploads.MIN_FREE_BYTES:
            coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
            raise ShareRefused("There is not enough free storage for this share")
        ledger = portal_pool.ledger_for(self.portal_server)
        if ledger is None:
            raise ShareRefused("The local pool cannot save this transfer")
        local_token = "mesh:" + local_node_id
        origin_upload_id, content_key = ticket["origin_upload_id"], ticket["content_key"]
        if ledger.has_peer_revocation(source_node, origin_upload_id, content_key):
            coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
            raise ShareRefused("This room share has been removed")
        ledger.note_started(transfer_id, name, ticket["size"], "Another computer", local_token,
                            storage_only=True, source_digest=content_key,
                            origin_node_id=source_node, origin_upload_id=origin_upload_id)
        with self._lock:
            state = {"id": job_id, "name": name, "size": ticket["size"], "received": 0,
                     "committed": 0, "state": "receiving", "note": "Connecting to source computer"}
            self._pulls[job_id] = state
            cancelled = threading.Event()
            self._pull_cancel[job_id] = cancelled
            self._pull_uploads[job_id] = transfer_id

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
                    self._pull_uploads.pop(job_id, None)
                try:
                    coordinator.revoke(source_node, ticket["job"], secrets.token_urlsafe(24))
                except (ConnectionError, ValueError):
                    pass  # Source ticket expires automatically if the source went offline.

        scope = task_runtime.shared().scope(deadline=3600.0)
        future = task_runtime.shared().submit("network", scope, run)
        if future is None:
            self.revoke(ticket["job"], local_node_id)
            ledger.note_stopped(transfer_id)
            with self._lock:
                self._pull_uploads.pop(job_id, None)
                self._pull_cancel.pop(job_id, None)
            raise ShareRefused("No background transfer capacity is available")
        with self._lock:
            self._pull_futures[job_id] = future
        return dict(state)

    def start_pull_url(self, share_url: str) -> dict:
        """Discover the source mesh node from a LAN share link and pull it."""
        bridge = self.bridge
        if bridge is None or not isinstance(share_url, str) or len(share_url) > 2048:
            raise ShareRefused("Mesh share links are unavailable")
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
            raise ShareRefused("The share link's computer is not present in this mesh")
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

