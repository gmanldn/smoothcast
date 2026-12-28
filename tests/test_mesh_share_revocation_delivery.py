"""Bounded source-outbox delivery and authenticated peer acknowledgement."""
from types import SimpleNamespace
import threading

import mesh_share_revocation_delivery as delivery
import mesh_share_rpc
from share_ledger import ShareLedger, entry_id


def test_offline_peer_stays_pending_then_acknowledges_durable_tombstone(tmp_path):
    origin, peer, digest, upload = "a" * 32, "b" * 32, "c" * 64, "share_upload"
    source_root, recipient_root = tmp_path / "source", tmp_path / "recipient"
    source_root.mkdir()
    recipient_root.mkdir()
    source = ShareLedger(source_root)
    source.note_started(upload, "clip.mkv", 12, storage_only=True, source_digest=digest)
    source.note_complete(upload)
    assert source.record_share_recipient(upload, peer)
    assert source.remove_with_revocation(entry_id(upload), origin, digest) == [peer]
    recipient = ShareLedger(recipient_root)

    class Bridge:
        online = False

        def local_node_id(self):
            return origin

        def member(self, node):
            return object() if self.online and node == peer else None

        def send(self, node, message):
            return worker.handle(message, sender=origin, sender_ip="10.0.0.1")

    worker = mesh_share_rpc.ShareWorker(lambda *_args: None, lambda *_args: False,
                                        lambda sender, identity, key: recipient.accept_peer_revocation(
                                            sender, identity, key))
    bridge = Bridge()
    node = SimpleNamespace(bridge=bridge, portal_server=SimpleNamespace(share_ledger=source),
                           _lock=threading.RLock())

    assert delivery.deliver(node) == 0
    assert source.pending_revocations(peer)
    assert recipient.has_peer_revocation(origin, upload, digest) is False

    bridge.online = True
    assert delivery.deliver(node) == 1
    assert source.pending_revocations(peer) == []
    assert recipient.has_peer_revocation(origin, upload, digest)
    assert ShareLedger(recipient_root).has_peer_revocation(origin, upload, digest)
