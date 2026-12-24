"""A verified second copy of the owner's files on another mesh computer (#9124)."""
from __future__ import annotations

import hashlib
from io import BytesIO
import threading
from types import SimpleNamespace

import mesh_backup
import mesh_backup_node
import mesh_share_app
import mesh_share_revocation_delivery
import mesh_share_rpc
import portal_pool
import portal_uploads
import share_ledger

HOLDER, KEEPER = "a" * 32, "b" * 32
PAYLOAD = b"owner film bytes " * 200_000
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class Bridge:
    def __init__(self, own, peer, other):
        self.own, self.peer, self.other = own, peer, other

    def local_node_id(self):
        return self.own

    def members(self):
        return [SimpleNamespace(node_id=self.peer, address="127.0.0.1")]

    def member(self, node):
        return self.members()[0] if node == self.peer else None

    def send(self, _node, message):
        return self.other().worker.handle(mesh_share_rpc.parse(message), sender=self.own,
                                          sender_ip="127.0.0.1")


def _upload(server, name="film.mkv", *, owner=True):
    uploads = server.uploads
    created = uploads.create("someone", name, len(PAYLOAD), storage_only=True, expected_sha256=DIGEST)
    uploads.append("someone", created["id"], f"bytes 0-{len(PAYLOAD) - 1}/{len(PAYLOAD)}",
                   len(PAYLOAD), BytesIO(PAYLOAD))
    uploads.finalize("someone", created["id"], storage_only=True)
    ledger = portal_pool.ledger_for(server)
    ledger.note_started(created["id"], name, len(PAYLOAD), "Someone", "p", storage_only=True,
                        owner=owner)
    ledger.note_complete(created["id"])
    return created["id"]


def _pair(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh_backup, "journal_path", lambda: tmp_path / "journal.json")
    monkeypatch.setattr(mesh_backup, "backup_dir", lambda: tmp_path / "unused")
    servers = [SimpleNamespace(uploads=portal_uploads.UploadManager(tmp_path / name))
               for name in ("holder", "keeper")]
    nodes = [mesh_share_app.ShareNode(server, "127.0.0.1") for server in servers]
    holder, keeper = nodes
    holder.bridge = Bridge(HOLDER, KEEPER, lambda: keeper)
    keeper.bridge = Bridge(KEEPER, HOLDER, lambda: holder)
    holder.backup.enabled = lambda: True
    keeper.backup.holding = mesh_backup.Store(tmp_path / "backups", headroom=0)

    def close():
        for node, server in zip(nodes, servers, strict=True):
            node.close()
            server.uploads.close()
    return holder, keeper, servers[0], close


def _place(holder, keeper):
    holder.backup.tick()
    thread = keeper.backup._pull_thread
    if thread is not None:
        thread.join(20)
    holder.backup.tick()


def _copies(tmp_path):
    return sorted(tmp_path.glob("backups/*.mkv"))


def test_owner_upload_gets_one_verified_copy_and_removal_deletes_it(tmp_path, monkeypatch):
    holder, keeper, server, close = _pair(tmp_path, monkeypatch)
    try:
        upload = _upload(server)
        _place(holder, keeper)
        [copy] = _copies(tmp_path)
        assert copy.read_bytes() == PAYLOAD
        assert holder.backup.journal.get(upload)["state"] == "verified"
        assert [row["name"] for row in keeper.backup.holding.journal.rows.values()] == ["film.mkv"]
        entry = server.share_ledger.entries()[0]
        assert entry["issued_to"] == [KEEPER] and entry["source_digest"] == DIGEST
        copy.unlink()  # a lost backup is noticed at the next check and copied again
        holder.backup.clock = lambda: 10 ** 10
        _place(holder, keeper)
        assert copy.read_bytes() == PAYLOAD
        assert server.share_ledger.remove_with_revocation(
            share_ledger.entry_id(upload), HOLDER, DIGEST) == [KEEPER]
        assert mesh_share_revocation_delivery.deliver(holder) == 1
        assert not copy.exists() and keeper.backup.holding.journal.rows == {}
    finally:
        close()


def test_guest_uploads_are_never_copied(tmp_path, monkeypatch):
    holder, keeper, server, close = _pair(tmp_path, monkeypatch)
    try:
        _upload(server, owner=False)
        _place(holder, keeper)
        assert holder.backup.journal.rows == {} and not (tmp_path / "backups").exists()
    finally:
        close()


def test_backups_are_off_unless_switched_on(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    assert not mesh_backup.enabled(config)
    config.write_text('{"mesh_backups": true}', encoding="utf-8")
    assert mesh_backup.enabled(config)
    holder, keeper, server, close = _pair(tmp_path, monkeypatch)
    try:
        holder.backup.enabled = lambda: False
        _upload(server)
        _place(holder, keeper)
        assert not (tmp_path / "backups").exists()
    finally:
        close()


def test_owner_torrent_is_copied_and_a_guest_torrent_is_not(tmp_path, monkeypatch):
    holder, keeper, server, close = _pair(tmp_path, monkeypatch)
    try:
        jobs = {}
        for job_id, owner in (("mine", "host"), ("theirs", "guest")):
            (tmp_path / "links" / job_id).mkdir(parents=True)
            (tmp_path / "links" / job_id / f"{job_id}.mkv").write_bytes(PAYLOAD)
            jobs[job_id] = SimpleNamespace(
                id=job_id, home="", owner=owner, size=len(PAYLOAD), digest=DIGEST, stage="ready",
                source=SimpleNamespace(kind="magnet"))
        server.link_jobs = SimpleNamespace(_lock=threading.Lock(), _jobs=jobs, root=tmp_path / "links")
        server.session_key_is_host = lambda key: key == "host"
        _place(holder, keeper)
        [copy] = _copies(tmp_path)
        assert copy.read_bytes() == PAYLOAD
        assert list(holder.backup.journal.rows) == ["link-mine"]
    finally:
        close()


def test_cap_and_free_disk_headroom_stop_backups_without_deleting(tmp_path):
    row = {"origin": HOLDER, "upload": "one", "sha256": DIGEST, "size": 60, "suffix": ".mkv"}
    held = mesh_backup.Store(tmp_path, cap=100, headroom=0)
    assert held.reserve("first", row)
    assert not held.reserve("second", row) and list(held.journal.rows) == ["first"]
    full_disk = mesh_backup.Store(tmp_path / "other", headroom=1000,
                                  disk_usage=lambda _p: SimpleNamespace(free=1059))
    assert not full_disk.reserve("first", row)
    assert mesh_backup.CAP_BYTES == 20 * 1024 ** 3 and mesh_backup.HEADROOM_BYTES > 0


def test_a_removed_upload_is_refused_and_bad_offers_are_rejected(tmp_path, monkeypatch):
    holder, keeper, _server, close = _pair(tmp_path, monkeypatch)
    try:
        offer = {"v": 1, "t": "backup", "upload": "gone", "name": "film.mkv", "size": 10,
                 "sha256": DIGEST, "request": "r" * 24}
        assert keeper.backup.offered(offer, HOLDER, "127.0.0.1") == "want"
        assert portal_pool.ledger_for(keeper.portal_server).accept_peer_revocation(HOLDER, "gone", DIGEST)
        assert keeper.backup.offered(offer, HOLDER, "127.0.0.1") == "refused"
        for bad in ({**offer, "upload": "../x"}, {**offer, "sha256": "qh:1"}, {**offer, "size": 0},
                    {**offer, "ticket": {"job": "j"}}):
            reply = keeper.worker.handle(bad, sender=HOLDER, sender_ip="127.0.0.1")
            assert reply["verdict"] == "invalid"
    finally:
        close()


def test_removal_is_still_owed_while_mesh_networking_is_off(tmp_path, monkeypatch):
    holder, keeper, server, close = _pair(tmp_path, monkeypatch)
    try:
        upload = _upload(server)
        _place(holder, keeper)
        entry = server.share_ledger.entries()[0]
        assert mesh_backup_node.prepare_removal_offline(server, share_ledger.entry_id(upload), entry)
        assert server.share_ledger.pending_revocations(KEEPER)
    finally:
        close()
