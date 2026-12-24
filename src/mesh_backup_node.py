"""Lazily place one verified copy of each owner file on another mesh computer (#9124).

Runs inside the existing Smart Share node: the holder offers a file over the
share control RPC with a ticket on the existing transfer listener, and the
receiver pulls it with the resumable, SHA-256-checked share receiver.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
import threading
import time

import error_log
import mesh_backup
import mesh_share_transfer
import portal_pool
import portal_upload_identity
import portal_upload_names
import portal_uploads
import task_runtime

INTERVAL = 60.0
RECHECK_SECONDS = 6 * 3600.0  # ask again whether a verified copy is still there
_HELD = ("have", "receiving", "want", "full")


def _sha256(path: Path, stopped) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(mesh_share_transfer.CHUNK):
            if stopped():
                raise OSError("stopped")
            digest.update(block)
    return digest.hexdigest()


class BackupNode:
    def __init__(self, node, *, journal: mesh_backup.Journal | None = None,
                 holding: mesh_backup.Store | None = None, enabled=mesh_backup.enabled,
                 clock=time.time) -> None:
        self.node, self.enabled, self.clock = node, enabled, clock
        self.journal = journal or mesh_backup.Journal(mesh_backup.journal_path())
        self.holding = holding or mesh_backup.Store(mesh_backup.backup_dir())
        self._lock = threading.Lock()
        self._pulling: str | None = None
        self._pull_thread: threading.Thread | None = None
        self._scope: task_runtime.Scope | None = None
        self._unusable: dict[str, list] = {}  # key -> stat that did not match its recorded digest

    # -- service ----------------------------------------------------------
    def start(self) -> None:
        if self._scope is not None:
            return
        runtime = task_runtime.shared()
        self._scope = runtime.scope()

        def run(scope: task_runtime.Scope) -> None:
            while not scope.wait(INTERVAL):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - a failed tick must not end the loop
                    error_log.log_throttled("mesh.backup", "A mesh backup pass failed",
                                            code="runtime.background_job_failed")
        runtime.spawn_daemon("mesh-backup", self._scope, run)

    def stop(self) -> None:
        if self._scope is not None:
            self._scope.cancel()

    def _stopped(self) -> bool:
        return self._scope is not None and self._scope.cancelled

    # -- holder: what needs a copy ----------------------------------------
    def scan(self) -> None:
        """Journal the owner's finished uploads and torrents; never a guest's."""
        server = self.node.portal_server
        ledger = portal_pool.ledger_for(server)
        if ledger is None:
            return
        live = set()  # a lost local file keeps its row, and so its backup
        for entry in ledger.entries():
            if (entry.get("owner") is not True or entry["state"] != "complete"
                    or entry.get("peer_received") or entry.get("origin_node_id")):
                continue
            live.add(entry["upload_id"])
            path = portal_pool._stored_path(server, entry)
            if path is not None:
                self._register(entry["upload_id"], entry["name"], path, "upload")
        for key, name, path, digest in self._torrents(server):
            live.add(key)
            self._register(key, name, path, "torrent", digest)
        for key, row in list(self.journal.rows.items()):
            gone = (key not in live if row.get("kind") == "upload"
                    else not Path(row.get("path", "")).is_file() and row.get("state") != "verified")
            if gone:  # removed by the owner, or nothing left to copy
                self.node.sender.revoke(row.get("job", ""))
                self.journal.drop(key)

    @staticmethod
    def _torrents(server):
        jobs = getattr(server, "link_jobs", None)
        if jobs is None:
            return []
        with jobs._lock:  # read only: finished, verified, asked for from this computer
            done = [(job.id, job.home or job.id, job.owner, job.size, job.digest)
                    for job in jobs._jobs.values()
                    if job.stage == "ready" and job.source.kind != "youtube"
                    and job.digest and job.size > 0]
        found = []
        for job_id, home, owner, size, digest in done:
            if not server.session_key_is_host(owner):
                continue
            for base, _dirs, files in os.walk(Path(jobs.root) / home):
                match = next((p for p in (Path(base) / f for f in files)
                              if not p.is_symlink() and p.stat().st_size == size), None)
                if match is not None:
                    found.append(("link-" + job_id, match.name, match, digest))
                    break
        return found

    def _register(self, key: str, name: str, path: Path, kind: str, digest: str = "") -> None:
        try:
            stat = list(portal_upload_identity._content_stat(path))
            row = self.journal.get(key)
            if row is not None and row.get("stat") == stat:
                return
            if self._unusable.get(key) == stat or (row is None and len(self.journal.rows) >= mesh_backup.MAX_ROWS):
                return  # never read a whole file again on every pass for nothing
            sha = _sha256(path, self._stopped)
            if (digest and sha != digest) or list(portal_upload_identity._content_stat(path)) != stat:
                self._unusable[key] = stat
                return
            self.journal.put(key, {"name": name, "path": str(path), "kind": kind, "size": stat[0],
                                   "stat": stat, "sha256": sha, "state": "wanted"})
        except (OSError, ValueError):
            return

    # -- holder: place one copy --------------------------------------------
    def tick(self) -> None:
        bridge = self.node.bridge
        if bridge is None or not self.enabled():
            return
        self.scan()
        now = self.clock()
        for key, row in list(self.journal.rows.items()):
            if row["state"] == "verified" and now - row.get("checked_at", 0) < RECHECK_SECONDS:
                continue
            if self._place(bridge, key, row) == "receiving":
                return  # one transfer at a time

    def _offer(self, bridge, peer_id: str, key: str, row: dict, ticket: dict | None) -> str:
        request = secrets.token_urlsafe(24)
        message = {"v": 1, "t": "backup", "upload": key, "name": row["name"], "size": row["size"],
                   "sha256": row["sha256"], "request": request}
        if ticket is not None:
            message["ticket"] = {k: ticket[k] for k in ("job", "port", "token")}
        try:
            reply = bridge.send(peer_id, message)
        except (ConnectionError, ValueError, RuntimeError):
            return ""
        verdict = reply.get("verdict") if isinstance(reply, dict) and reply.get("request") == request else ""
        return verdict if verdict in _HELD else ""

    def _place(self, bridge, key: str, row: dict) -> str:
        peers = [m.node_id for m in bridge.members() if m.node_id != bridge.local_node_id()]
        target = row.get("target")
        if target in peers:
            peers = [target]  # resume where the bytes already are
        elif target and row["state"] == "verified" and self.clock() - row.get("checked_at", 0) < 7 * 86400:
            return ""  # its holder is only away
        for peer_id in peers:
            if bridge.member(peer_id) is None:
                continue
            verdict = self._offer(bridge, peer_id, key, row, None)
            if verdict == "want":
                verdict = self._send_ticket(bridge, peer_id, key, row)
            if verdict == "have":
                self.node.sender.revoke(row.get("job", ""))
                self.journal.put(key, {**(self.journal.get(key) or row), "target": peer_id, "state": "verified",
                                       "checked_at": self.clock()})
                return verdict
            if verdict == "receiving":
                self.journal.put(key, {**(self.journal.get(key) or row), "target": peer_id, "state": "receiving"})
                return verdict
        if target:
            self.journal.put(key, {**row, "target": "", "state": "wanted"})
        return ""

    def _send_ticket(self, bridge, peer_id: str, key: str, row: dict) -> str:
        peer = bridge.member(peer_id)
        ledger = portal_pool.ledger_for(self.node.portal_server)
        if peer is None or ledger is None:
            return ""
        # Remember the recipient before it can hold bytes, so removal reaches it.
        if row["kind"] == "upload" and not ledger.record_backup(key, peer_id, row["sha256"]):
            return ""
        job = hashlib.sha256(f"backup:{peer_id}:{key}:{row['sha256']}".encode()).hexdigest()[:32]
        self.journal.put(key, {**row, "job": job, "node": bridge.local_node_id(), "target": peer_id})
        try:
            ticket = self.node.sender.issue(job, Path(row["path"]), row["size"], row["sha256"],
                                            peer_id, peer.address, verified_stat=tuple(row["stat"]))
        except (OSError, ValueError, mesh_share_transfer.ShareTransferError):
            return ""
        return self._offer(bridge, peer_id, key, self.journal.get(key) or row, ticket)

    # -- receiver ----------------------------------------------------------
    def offered(self, message: dict, sender: str, sender_ip: str) -> str:
        """Answer one offer from an authenticated mesh member; quick, never blocks."""
        ledger = portal_pool.ledger_for(self.node.portal_server)
        upload, sha, size = message["upload"], message["sha256"], message["size"]
        if ledger is None or ledger.has_peer_revocation(sender, upload, sha):
            return "refused"
        key = self.holding.key(sender, upload, sha)
        if self.holding.complete(key):
            return "have"
        try:
            name, suffix, _audio = portal_upload_names._safe_name(message["name"], allow_other=True)
        except portal_uploads.UploadError:
            return "refused"
        with self._lock:
            if self._pulling is not None:
                return "receiving" if self._pulling == key else "refused"
            row = {"origin": sender, "upload": upload, "sha256": sha, "size": size, "suffix": suffix,
                   "name": name}  # so a backup can still be identified if its owner's disk dies
            ticket = message.get("ticket")
            if not self.holding.reserve(key, row, commit=ticket is not None):
                return "full"
            if ticket is None:
                return "want"
            self._pulling = key
        runtime = task_runtime.shared()
        self._pull_thread = runtime.spawn_daemon(
            "mesh-backup-pull", runtime.scope(),
            lambda scope: self._pull(scope, key, row, sender_ip, ticket))
        if self._pull_thread is None:
            self._pulling = None
            return "refused"
        return "receiving"

    def _pull(self, scope, key: str, row: dict, host: str, ticket: dict) -> None:
        ledger = portal_pool.ledger_for(self.node.portal_server)

        def removed() -> bool:
            return ledger is not None and ledger.has_peer_revocation(row["origin"], row["upload"], row["sha256"])

        try:
            mesh_share_transfer.ShareReceiver(self.holding.directory).receive(
                host, ticket["port"], ticket["job"], ticket["token"],
                self.holding.path(key, row["suffix"]), size=row["size"], sha256=row["sha256"],
                cancelled=lambda: scope.cancelled or removed() or self.holding.low_on_disk())
            self.holding.finish(key)
        except (OSError, mesh_share_transfer.ShareTransferError):
            pass  # the partial and its offset stay reserved; the next offer resumes
        finally:
            if removed():
                self.holding.forget(key)
            with self._lock:
                self._pulling = None

    def forget(self, origin: str, upload: str, sha: str) -> bool:
        key = self.holding.key(origin, upload, sha)
        with self._lock:
            if self._pulling == key:
                return False  # the pull is cancelling; the sender retries the removal
        return self.holding.forget(key)


def prepare_removal_offline(server, public_id: str, entry: dict) -> bool:
    """Owe the backup its removal even while mesh networking is not running."""
    row = mesh_backup.Journal(mesh_backup.journal_path()).get(entry.get("upload_id", ""))
    ledger = portal_pool.ledger_for(server)
    if row is None or ledger is None or not row.get("node"):
        return False
    return ledger.remove_with_revocation(
        public_id, row["node"], entry.get("source_digest", "")) is not None
