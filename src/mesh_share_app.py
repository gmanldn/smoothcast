"""Portal-side owner for issuing direct Smart Share peer tickets."""
from __future__ import annotations

import hashlib
import re
import threading

import mesh_acquisition_transfer
import mesh_backup_node
import mesh_share_app_transfer
import mesh_share_rpc
import mesh_share_transfer
import mesh_share_revocation_cleanup
import mesh_share_revocation_delivery
import portal_pool
import portal_share_files
import portal_uploads


class ShareNode(mesh_share_app_transfer.ShareTransferMixin):
    def __init__(self, portal_server, bind_ip: str) -> None:
        self.portal_server = portal_server
        self.bind_ip = bind_ip
        self.server = mesh_acquisition_transfer.TransferServer(bind_ip)
        self.sender = mesh_share_transfer.ShareSender(self.server)
        self.backup = mesh_backup_node.BackupNode(self)
        self.worker = mesh_share_rpc.ShareWorker(self.issue, self.revoke, self.revoke_media,
                                                 self.backup.offered)
        self.bridge = None
        self._lock = threading.RLock()
        self._tickets: dict[str, tuple[str, str]] = {}  # job -> (recipient node, source share token)
        self._pulls: dict[str, dict] = {}
        self._pull_futures: dict[str, object] = {}
        self._pull_cancel: dict[str, threading.Event] = {}
        self._pull_uploads: dict[str, str] = {}

    def attach(self, bridge) -> None:
        self.bridge = bridge
        bridge.on_member_up = self.dispatch_revocations
        self.portal_server.mesh_share_bridge = bridge
        self.portal_server.mesh_share_node = self
        self.dispatch_revocations()
        self.backup.start()

    def prepare_removal(self, public_id: str, entry: dict) -> bool:
        """Persist the revocation outbox before UploadManager unpublishes bytes."""
        ledger = portal_pool.ledger_for(self.portal_server)
        if ledger is None or self.bridge is None:
            return False
        return ledger.remove_with_revocation(
            public_id, self.bridge.local_node_id(), entry.get("source_digest", "")) is not None

    def dispatch_revocations(self, *_args) -> bool:
        delivered = mesh_share_revocation_delivery.schedule(self)
        cleaned = mesh_share_revocation_cleanup.schedule(self)
        return delivered and cleaned

    def retry_revoked_copies(self) -> bool:
        return mesh_share_revocation_cleanup.schedule(self)

    def issue(self, share_token: str, recipient_node: str, recipient_ip: str) -> dict | None:
        ledger = portal_pool.ledger_for(self.portal_server)
        upload_id = ledger.resolve_share(share_token) if ledger is not None else None
        if upload_id is None or self.portal_server.uploads is None:
            return None
        if ledger is None:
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
        if ledger is None:
            return False
        accepted = ledger.accept_peer_revocation(origin_node_id, upload_id, content_key)
        if accepted:
            revoked = {entry["upload_id"] for entry in ledger.entries()
                       if (entry.get("origin_node_id"), entry.get("origin_upload_id"),
                           entry.get("source_digest")) == (origin_node_id, upload_id, content_key)}
            with self._lock:
                for job_id, transfer_id in self._pull_uploads.items():
                    if transfer_id in revoked:
                        event = self._pull_cancel.get(job_id)
                        if event is not None:
                            event.set()
            mesh_share_revocation_cleanup.schedule(self)
            backup = getattr(self, "backup", None)
            accepted = backup is None or backup.forget(origin_node_id, upload_id, content_key)
        return accepted

    def close(self) -> None:
        self.portal_server.mesh_share_bridge = None
        self.portal_server.mesh_share_node = None
        self.backup.stop()
        self.server.close()
        with self._lock:
            jobs = list(self._tickets)
            self._tickets.clear()
        for job in jobs:
            self.sender.revoke(job)
