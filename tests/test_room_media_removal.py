"""Room-managed media removal (#5470) through the real pool and upload store."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import hashlib
import os
import unittest
from unittest.mock import patch

import growing_http
import media_catalogue
import portal_pool
import portal_uploads
import room_checkpoint
import room_journal
import room_store
import share_ledger


class RoomMediaRemovalTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.playing = None
        self.uploads = portal_uploads.UploadManager(
            self.root, active_playback_path=lambda: self.playing)
        self.addCleanup(self.uploads.close)
        self.ledger = share_ledger.ShareLedger(self.root)
        self.server = SimpleNamespace(
            uploads=self.uploads, share_ledger=self.ledger,
            room=SimpleNamespace(snapshot=lambda: {"participants": []}),
            _session_key=lambda token: token,
            session_display_name=lambda token: token,
            session_participant=lambda token: token)
        self.ident = "a" * 32
        self.path = self.root / (self.ident + ".mkv")
        self.path.write_bytes(b"room copy")
        self.original = self.root / "my-original.mkv"
        self.original.write_bytes(b"room copy")
        self.catalogue = self.uploads._media_catalogue()
        self.catalogue.put(media_catalogue.MediaRecord(
            self.ident, hashlib.sha256(b"room copy").hexdigest(), 9,
            "Film.mkv", "published", self.ident))
        self.ledger.note_started(self.ident, "Film.mkv", 9, "Alice", "alice")
        self.ledger.note_complete(self.ident)
        self.public = share_ledger.entry_id(self.ident)

    def remove(self, item=None):
        responses = []
        handler = SimpleNamespace(
            server=self.server, _cookie_token=lambda: "bob",
            _send=lambda status, body: responses.append(status),
            _error=lambda status, message: responses.append(status),
            _exception_error=lambda exc: responses.append(exc.status))
        portal_pool.post(handler, {"action": "remove", "id": item or self.public})
        return responses[0]

    def visible(self, participant):
        return portal_pool.document(self.server, participant, "video", "", 0)

    def test_other_participant_removes_room_copy_and_every_view(self):
        self.assertEqual(self.remove(), 200)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.original.exists())
        self.assertEqual(self.catalogue.get(self.ident).state, "unavailable")
        self.assertEqual(self.uploads.completed_media(), [])
        for participant in ("alice", "bob"):
            doc = self.visible(participant)
            self.assertEqual(doc["items"], [])
            self.assertEqual(doc["counts"]["video"], 0)
        self.assertEqual(share_ledger.ShareLedger(self.root).entries(), [])
        self.ledger.note_complete(self.ident)  # a late completion cannot recreate the row
        self.assertEqual(self.visible("alice")["items"], [])
        self.assertEqual(self.remove(), 404)
        reopened = portal_uploads.UploadManager(self.root)
        try:
            self.assertEqual(reopened.completed_media(), [])
        finally:
            reopened.close()

    def test_queued_or_playing_media_refuses_without_mutation(self):
        self.assertTrue(self.uploads.pin_queue_paths([str(self.path)]))
        self.assertEqual(self.remove(), 409)
        self.uploads.confirm_queue_checkpoint()
        self.playing = self.path
        self.assertEqual(self.remove(), 409)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.catalogue.get(self.ident).state, "published")
        self.assertEqual(len(self.visible("bob")["items"]), 1)

    def test_a_file_queued_only_in_the_journal_is_refused_with_a_reason(self):
        """#10307: the saved queue is out of date while the journal holds the real one."""
        config = TemporaryDirectory()
        self.addCleanup(config.cleanup)
        checkpoint = Path(config.name) / "room-checkpoint.json"
        log = checkpoint.with_name(room_journal.JOURNAL_NAME)
        store = room_store.RoomStore()
        store.adopt_journal(room_journal.RoomJournal(log))
        self.assertTrue(store.submit(
            room_store.Command(room_store.ADD, "k", str(self.path), "Film.mkv")).ok)
        room_checkpoint.write_checkpoint(checkpoint, [], journaled=True)
        self.uploads._checkpoint = checkpoint
        with self.assertRaisesRegex(portal_uploads.UploadError, "Remove the file from Up Next") as queued:
            self.uploads.remove_room_media(self.ident, "Film.mkv")
        self.assertEqual(queued.exception.status, 409)
        log.write_bytes(log.read_bytes() + b"rubbish\n")
        with self.assertRaisesRegex(portal_uploads.UploadError, "Restart SmoothCast") as unread:
            self.uploads.remove_room_media(self.ident, "Film.mkv")
        self.assertEqual(unread.exception.status, 409)
        self.assertEqual(self.remove(), 409)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.catalogue.get(self.ident).state, "published")
        room_checkpoint.write_checkpoint(checkpoint, [])
        self.assertEqual(self.remove(), 200)
        self.assertFalse(self.path.exists())

    def test_peer_received_copy_cannot_bypass_queue_pin_or_catalogue_unpublish(self):
        entry = self.ledger._entries[self.ident]
        entry["peer_received"] = True
        self.ledger._save(strict=True)
        self.assertTrue(self.uploads.pin_queue_paths([str(self.path)]))

        self.assertEqual(self.remove(), 409)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.catalogue.get(self.ident).state, "published")
        self.assertEqual(len(self.visible("bob")["items"]), 1)

    def test_verified_peer_copy_removes_safely_without_catalogue_record(self):
        entry = self.ledger._entries[self.ident]
        entry.update(peer_received=True, verified_stat=list(portal_uploads._content_stat(self.path)))
        self.ledger._save(strict=True)
        self.uploads._media_catalogue = lambda: SimpleNamespace(get=lambda _media_id: None)

        self.assertEqual(self.remove(), 200)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.original.exists())
        self.assertEqual(self.ledger.entries(), [])

    def test_issued_share_persists_revocation_before_upload_removal(self):
        peer, digest = "b" * 32, hashlib.sha256(b"room copy").hexdigest()
        entry = self.ledger._entries[self.ident]
        entry.update(storage_only=True, source_digest=digest, issued_to=[peer])
        self.ledger._save(strict=True)
        origin = "c" * 32

        class ShareNode:
            def prepare_removal(inner_self, public_id, row):
                return self.ledger.remove_with_revocation(public_id, origin, row["source_digest"]) is not None

            def dispatch_revocations(inner_self):
                inner_self.dispatched = True

        node = ShareNode()
        self.server.mesh_share_node = node

        self.assertEqual(self.remove(), 200)
        outbox = share_ledger.ShareLedger(self.root).origin_revocation_outbox()
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox[0]["pending"], [peer])
        self.assertEqual(outbox[0]["content_key"], digest)
        self.assertTrue(node.dispatched)

    def test_pinned_removal_never_persists_a_peer_revocation(self):
        peer, digest = "b" * 32, hashlib.sha256(b"room copy").hexdigest()
        entry = self.ledger._entries[self.ident]
        entry.update(storage_only=True, source_digest=digest, issued_to=[peer])
        self.ledger._save(strict=True)
        node = SimpleNamespace(
            prepare_removal=lambda public_id, row: self.ledger.remove_with_revocation(
                public_id, "c" * 32, row["source_digest"]) is not None,
            dispatch_revocations=lambda: None)
        self.server.mesh_share_node = node
        self.assertTrue(self.uploads.pin_queue_paths([str(self.path)]))

        self.assertEqual(self.remove(), 409)
        self.assertEqual(self.ledger.origin_revocation_outbox(), [])
        self.assertTrue(self.path.exists())

    def test_unknown_item_and_original_path_cannot_be_deleted(self):
        self.assertEqual(self.remove(str(self.original)), 404)
        self.assertEqual(self.remove("arbitrary-library-key"), 404)
        self.assertTrue(self.original.exists())
        self.assertTrue(self.path.exists())

    def test_ledger_write_failure_is_not_success_and_can_retry(self):
        with patch.object(share_ledger.store, "replace_bytes", side_effect=OSError("disk")):
            self.assertEqual(self.remove(), 507)
        self.assertEqual(len(self.ledger.entries()), 1)
        self.assertEqual(self.remove(), 200)
        self.assertEqual(share_ledger.ShareLedger(self.root).entries(), [])

    def test_progressive_alias_is_never_deleted_without_reader_reconciliation(self):
        partial = self.uploads._partial_path(self.ident)
        partial.write_bytes(b"progressive")
        self.playing = partial
        self.assertEqual(self.remove(), 409)
        self.assertTrue(partial.exists())
        self.assertTrue(self.path.exists())

    def test_expired_history_can_be_removed_without_touching_originals(self):
        missing = "b" * 32
        self.ledger.note_started(missing, "Missing.mkv", 10, "Alice", "alice")
        doc = self.visible("bob")  # reconciles expired transfer to incomplete
        self.assertEqual({row["state"] for row in doc["items"]}, {"incomplete", "ready"})
        self.assertEqual(self.remove(share_ledger.entry_id(missing)), 200)
        self.assertEqual(len(self.visible("bob")["items"]), 1)
        self.assertTrue(self.original.exists())

    def test_uncertain_playback_authority_fails_closed(self):
        self.uploads._active_playback_path = lambda: object()
        self.assertEqual(self.remove(), 409)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.catalogue.get(self.ident).state, "published")

    def _make_progressive(self) -> Path:
        """Reproduce a completed early-cast upload (#5470).

        The live source stays at the partial name and a durable final-name
        hard link shares its inode; growing_http owns the reader lease.
        """
        self.path.unlink()
        partial = self.uploads._partial_path(self.ident)
        partial.write_bytes(b"room copy")
        os.link(partial, self.path)
        self.addCleanup(growing_http.unregister, partial)
        self.assertTrue(growing_http.register(
            partial, growing_http.PartialFile(partial, 9, lambda: (9, 0.0))))
        return partial

    def test_live_progressive_reader_lease_blocks_room_removal(self):
        partial = self._make_progressive()
        self.assertEqual(self.remove(), 409)
        self.assertTrue(partial.exists())
        self.assertTrue(self.path.exists())
        self.assertEqual(self.catalogue.get(self.ident).state, "published")

    def test_released_progressive_reader_lease_reclaims_retained_partial(self):
        partial = self._make_progressive()
        growing_http.release_for(partial)  # authoritative reader lease released
        self.assertFalse(growing_http.is_arriving(partial))
        self.assertEqual(self.remove(), 200)
        self.assertFalse(partial.exists())
        self.assertFalse(self.path.exists())
        self.assertEqual(self.catalogue.get(self.ident).state, "unavailable")
        self.assertEqual(share_ledger.ShareLedger(self.root).entries(), [])


if __name__ == "__main__":
    unittest.main()
