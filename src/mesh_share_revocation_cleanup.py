"""Bounded retry for room-owned copies hidden by durable revocation tombstones."""
from __future__ import annotations

import mesh_upload_cache
import portal_pool
import portal_uploads
import share_ledger
import task_runtime

MAX_ATTEMPTS = 64
DEADLINE = 120.0


def schedule(node) -> bool:
    with node._lock:
        if getattr(node, "_revocation_cleanup_running", False):
            return True
        node._revocation_cleanup_running = True

    def run(_scope) -> None:
        try:
            cleanup(node)
        finally:
            with node._lock:
                node._revocation_cleanup_running = False

    runtime = task_runtime.shared()
    if runtime.submit("network", runtime.scope(deadline=DEADLINE), run) is not None:
        return True
    with node._lock:
        node._revocation_cleanup_running = False
    return False


def cleanup(node) -> int:
    """Delete only matching peer copies; tombstones keep pinned rows unavailable."""
    server = node.portal_server
    ledger = portal_pool.ledger_for(server)
    uploads = getattr(server, "uploads", None)
    if ledger is None or uploads is None:
        return 0
    removed = 0
    with node._lock:
        active = set(getattr(node, "_pull_uploads", {}).values())
    for entry in ledger.revoked_peer_entries()[:MAX_ATTEMPTS]:
        if entry["upload_id"] in active:
            continue
        stored = portal_pool._stored_path(server, entry)
        cache_key = mesh_upload_cache.key_of(stored) if stored is not None else entry.get("source_digest")
        storage_id = entry.get("storage_upload_id") or entry["upload_id"]
        raw_stat = entry.get("verified_stat")
        verified_stat = (tuple(raw_stat) if isinstance(raw_stat, list) and len(raw_stat) == 3
                         and all(type(value) is int for value in raw_stat) else None)
        try:
            uploads.remove_room_media(storage_id, entry["name"], verified_stat=verified_stat)
            mesh_upload_cache.forget(server, cache_key)
            if ledger.remove(share_ledger.entry_id(entry["upload_id"])):
                removed += 1
        except (portal_uploads.UploadError, OSError):
            # Pins, inaccessible files, or a ledger write failure remain owed;
            # the tombstone suppresses availability and a later sweep retries.
            continue
    return removed
