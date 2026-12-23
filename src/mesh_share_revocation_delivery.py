"""Bounded background delivery for the durable room-media revocation outbox."""
from __future__ import annotations

import secrets

import mesh_share_rpc
import portal_pool
import task_runtime

MAX_ATTEMPTS = 64
DEADLINE = 240.0


def schedule(node) -> bool:
    with node._lock:
        if getattr(node, "_revocation_delivery_running", False):
            return True
        node._revocation_delivery_running = True

    def run(_scope) -> None:
        try:
            deliver(node)
        finally:
            with node._lock:
                node._revocation_delivery_running = False

    runtime = task_runtime.shared()
    if runtime.submit("network", runtime.scope(deadline=DEADLINE), run) is not None:
        return True
    with node._lock:
        node._revocation_delivery_running = False
    return False


def deliver(node) -> int:
    bridge = node.bridge
    ledger = portal_pool.ledger_for(node.portal_server)
    if bridge is None or ledger is None:
        return 0
    origin = bridge.local_node_id()
    coordinator = mesh_share_rpc.ShareCoordinator(bridge.send)
    attempts = acknowledgements = 0
    for row in ledger.origin_revocation_outbox():
        for recipient in row["pending"]:
            if attempts >= MAX_ATTEMPTS:
                return acknowledgements
            if bridge.member(recipient) is None:
                continue
            attempts += 1
            try:
                accepted = coordinator.revoke_media(
                    recipient, row["upload_id"], row["content_key"], secrets.token_urlsafe(24))
            except (ConnectionError, ValueError, RuntimeError):
                continue
            if accepted and ledger.acknowledge_revocation(
                    origin, row["upload_id"], row["content_key"], recipient):
                acknowledgements += 1
    return acknowledgements
