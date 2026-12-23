from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from types import SimpleNamespace

import media_catalogue
import mesh_share_app
import mesh_share_revocation_cleanup
import portal_pool
import portal_upload_identity
import portal_uploads
import share_ledger
import share_ledger_revocations


def _peer_copy(server, ledger, upload_id: str, origin: str, origin_upload: str,
               payload: bytes, name: str) -> tuple[str, str]:
    digest = hashlib.sha256(payload).hexdigest()
    path = server.uploads.root / f"{upload_id}.mkv"
    path.write_bytes(payload)
    server.uploads._media_catalogue().put(
        media_catalogue.MediaRecord(upload_id, digest, len(payload), name, "published", upload_id))
    ledger.note_started(upload_id, name, len(payload), "Another computer", "mesh",
                        storage_only=True, source_digest=digest,
                        origin_node_id=origin, origin_upload_id=origin_upload)
    assert ledger.note_peer_complete(upload_id, portal_upload_identity._content_stat(path),
                                     origin_node_id=origin, origin_upload_id=origin_upload)
    return digest, str(path)


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh_share_revocation_cleanup, "schedule", lambda _node: True)
    uploads = portal_uploads.UploadManager(tmp_path)
    ledger = share_ledger.ShareLedger(tmp_path)
    server = SimpleNamespace(
        uploads=uploads, share_ledger=ledger,
        _session_key=lambda token: token,
        session_display_name=lambda _key: "Someone",
        session_participant=lambda _token: "participant",
        _active_playback_path=lambda: None,
    )
    node = object.__new__(mesh_share_app.ShareNode)
    node.portal_server = server
    node._lock = threading.RLock()
    node._pull_uploads = {}
    node._pull_cancel = {}
    server.mesh_share_node = node
    return server, ledger, node


def test_revocation_hides_and_removes_only_exact_peer_copy(tmp_path, monkeypatch):
    server, ledger, node = _setup(tmp_path, monkeypatch)
    origin, origin_upload = "a" * 32, "origin_upload"
    digest, path = _peer_copy(server, ledger, "1" * 32, origin, origin_upload,
                              b"revoked room copy", "revoked.mkv")
    _other_digest, other_path = _peer_copy(server, ledger, "2" * 32, origin,
                                            "other_upload", b"other copy", "other.mkv")
    original = tmp_path.parent / "original.mkv"
    original.write_bytes(b"original library file")

    assert node.revoke_media(origin, origin_upload, digest)
    assert ledger.has_peer_revocation(origin, origin_upload, digest)
    rows, _asks = portal_pool._shared_rows(server, "")
    assert [row["title"] for row in rows] == ["other.mkv"]
    response = []
    handler = SimpleNamespace(
        server=server, _cookie_token=lambda: "participant",
        _error=lambda status, _message: response.append(status),
        _send=lambda status, _body: response.append(status),
    )
    portal_pool.post(handler, {"action": "play", "id": share_ledger.entry_id("1" * 32)})
    assert response == [404]
    assert mesh_share_revocation_cleanup.cleanup(node) == 1
    assert not Path(path).exists()
    assert Path(other_path).exists()
    assert original.read_bytes() == b"original library file"
    assert server.uploads._media_catalogue().get("1" * 32).state == "unavailable"
    server.uploads.close()


def test_pinned_copy_stays_hidden_until_retry_after_restart(tmp_path, monkeypatch):
    server, ledger, node = _setup(tmp_path, monkeypatch)
    origin, origin_upload = "b" * 32, "remote_upload"
    digest, path = _peer_copy(server, ledger, "3" * 32, origin, origin_upload,
                              b"pinned room copy", "pinned.mkv")
    assert server.uploads.pin_queue_paths([path])

    assert node.revoke_media(origin, origin_upload, digest)
    rows, asks = portal_pool._shared_rows(server, "")
    assert rows == [] and asks == []
    assert mesh_share_revocation_cleanup.cleanup(node) == 0
    assert Path(path).exists()

    restored = share_ledger.ShareLedger(
        tmp_path, clock=lambda: ledger._clock() + share_ledger_revocations.PEER_TTL + 1)
    server.share_ledger = restored
    assert restored.has_peer_revocation(origin, origin_upload, digest)
    rows, asks = portal_pool._shared_rows(server, "")
    assert rows == [] and asks == []
    server.uploads.confirm_queue_checkpoint()
    assert mesh_share_revocation_cleanup.cleanup(node) == 1
    assert not Path(path).exists()
    assert restored.entries() == []
    server.uploads.close()


def test_tombstone_blocks_late_peer_completion(tmp_path, monkeypatch):
    server, ledger, node = _setup(tmp_path, monkeypatch)
    origin, origin_upload = "c" * 32, "late_upload"
    digest = hashlib.sha256(b"late bytes").hexdigest()
    upload_id = "4" * 32
    partial = server.uploads._partial_path(upload_id, storage_only=True)
    partial.write_bytes(b"late")
    ledger.note_started(upload_id, "late.mkv", 9, "Another computer", "mesh",
                        storage_only=True, source_digest=digest,
                        origin_node_id=origin, origin_upload_id=origin_upload)
    cancelled = threading.Event()
    node._pull_uploads["late-job"] = upload_id
    node._pull_cancel["late-job"] = cancelled

    assert node.revoke_media(origin, origin_upload, digest)
    assert cancelled.is_set()
    assert not ledger.note_peer_complete(
        upload_id, (1, 2, 9), origin_node_id=origin, origin_upload_id=origin_upload)
    rows, _asks = portal_pool._shared_rows(server, "")
    assert rows == []
    assert partial.exists()  # an unverified partial is never promoted into a room copy
    assert ledger.has_peer_revocation(origin, origin_upload, digest)
    server.uploads.close()
