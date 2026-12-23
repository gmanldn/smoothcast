"""LAN upload activity and room projections; no file I/O or worker admission."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Protocol


class _UploadSummary(Protocol):
    """Structural display contract; no dependency on the upload engine."""
    received: int
    committed: int
    size: int
    complete_path: Path | None
    media_catalogued: bool
    keep_partial: bool
    directory_synced: bool
    storage_only: bool
    receipt_saved: bool
    early_cast: str
    created_at: float
    upload_id: str
    name: str
    client: str


def _human_rate(value: int) -> str:
    rate = float(max(0, value))
    for unit in ("B/s", "KB/s", "MB/s"):
        if rate < 1024:
            return f"{rate:.0f} {unit}" if unit == "B/s" else f"{rate:.1f} {unit}"
        rate /= 1024
    return f"{rate:.1f} GB/s"


def format_portal_activity(uploads: list[dict]) -> str:
    """One-line summary of LAN client activity for the desktop shared-room card."""
    if not uploads:
        return "No client activity"
    parts = []
    for item in uploads[-3:]:
        name = item.get("name") or "video"
        phase = item.get("phase") or "receiving"
        client = item.get("client") or ""
        prefix = f"{client} · " if client else ""
        percent = int(item.get("percent") or 0)
        if phase in {"complete", "finalizing"}:
            parts.append(f"{prefix}{name}: received")
        elif phase == "casting":
            parts.append(f"{prefix}{name}: casting now ({percent}% received)")
        else:
            parts.append(f"{prefix}{name}: receiving {percent}% "
                         f"({_human_rate(int(item.get('bytes_per_second') or 0))})")
    return "  •  ".join(parts)


def stale_early_casts(casting: dict, *, now: float, busy: bool,
                      now_playing: str | None, grace: float) -> list[str]:
    """Early casts that are neither still starting nor playing, past the grace.

    ``casting`` maps upload id to ``(path, started_monotonic)``. A cast the GUI
    never actually started is reported so the finished file can be cast instead.
    """
    stale = []
    for upload_id, (path, started) in casting.items():
        if busy or now_playing == path or now - started < grace:
            continue
        stale.append(upload_id)
    return stale


def _room_transfer_id(upload_id: str) -> str:
    """Public correlation ID; never expose the private resumable-upload handle."""
    return hashlib.sha256(("room-transfer:" + upload_id).encode()).hexdigest()[:24]


def upload_summary(upload: _UploadSummary, now: float) -> dict:
    """Best-effort display only; never wait for a network chunk on GTK.

    The immutable file identity and published, fsynced offset are safe to
    sample independently. Capture the offset once so all displayed values
    agree. Authoritative status, cancellation and mutations retain locks.
    """
    received = upload.received
    durable = upload.committed
    committed = min(received, durable)
    complete = (received == durable == upload.size
                and upload.complete_path is not None and upload.media_catalogued
                and upload.directory_synced
                and (not upload.storage_only or upload.receipt_saved))
    if complete:
        phase = "complete"
    elif upload.early_cast in {"requested", "active"}:
        phase = "casting"
    elif received >= upload.size:
        phase = "finalizing"
    else:
        phase = "receiving"
    elapsed = max(0.001, now - upload.created_at)
    return {
        "id": upload.upload_id, "name": upload.name, "size": upload.size,
        "received": received, "committed": committed,
        "complete": complete,
        "client": upload.client, "phase": phase,
        "percent": (100 * received // upload.size) if upload.size else 0,
        "bytes_per_second": int(received / elapsed),
    }


def room_queue_receipts(uploads, queue_ids: set[str]) -> dict[str, dict]:
    """Historical accepted, durable upload facts for exact queue identities.

    No filesystem work, private upload handle, owner or path in the result.
    The existing saved receipt is recovered on bounce; this is not a new
    assertion that the underlying file is currently reachable.
    """
    if not queue_ids:
        return {}
    from queue_metadata import portal_queue_id
    receipts = {}
    for upload in uploads:
        path = upload.complete_path
        if (path is None or upload.cancelled or not upload.cast_submitted
                or not upload.receipt_saved or not upload.media_catalogued
                or not upload.directory_synced or upload.committed != upload.size
                or upload.received != upload.size):
            continue
        queue_id = portal_queue_id(str(path))
        if queue_id in queue_ids:
            receipts[queue_id] = {
                "stage": "ready", "size": upload.size,
                "received": upload.received, "committed": upload.committed,
                "kind": "audio" if upload.audio_only else "video",
                "source": "Upload → room",
            }
    return receipts


def room_transfers(uploads, announced, now: float, partial_ttl: float) -> list[dict]:
    """Authenticated room projection of submitted, not-yet-delivered media.

    Never expose the upload handle, owner, IP, path or target consent token.
    Read published offsets without waiting on a network writer's file lock.
    Completed accepted actions belong to the actual queue/playback status.
    """
    rows = []
    for upload in reversed(uploads):
        if upload.cancelled or upload.storage_only or (upload.cast_submitted and upload.receipt_saved):
            continue
        receipt_pending = upload.cast_submitted and not upload.receipt_saved
        if now - upload.last_at > partial_ttl and not receipt_pending and not upload.dispatch_pending:
            continue
        received = upload.received
        if receipt_pending:
            stage = "receipt_pending"
        elif upload.dispatch_pending:
            stage = "submitting"
        elif upload.early_cast in {"requested", "active"} and received < upload.size:
            stage = "buffering"
        elif received >= upload.size:
            durable = (received == upload.committed == upload.size
                       and upload.complete_path is not None and upload.directory_synced
                       and upload.media_catalogued)
            stage = "awaiting_acceptance" if durable else "verifying"
        else:
            stage = "receiving"
        rows.append({
            "id": _room_transfer_id(upload.upload_id),
            "title": upload.name,
            "media_kind": "audio" if upload.audio_only else "video",
            "received": received,
            "committed": min(received, upload.committed),
            "size": upload.size,
            "intent": "queue" if upload.queue_only else "cast",
            "stage": stage,
            **({"batch_index": upload.batch_index, "batch_total": upload.batch_total}
               if upload.batch_total > 1 else {}),
        })
        if len(rows) >= 24:
            break
    rows = list(reversed(rows))
    for owner_key, (expires, held) in list(announced.items()):
        if expires < now:
            announced.pop(owner_key, None)
            continue
        for index, row in enumerate(held):
            if len(rows) >= 24:
                break
            rows.append({
                "id": hashlib.sha256(f"room-wait:{owner_key}:{index}:{row['name']}".encode()).hexdigest()[:24],
                "title": row["name"],
                "media_kind": "audio" if row["audio"] else "video",
                "received": 0,
                "size": row["size"],
                "intent": "queue" if (row["queue"] or row["audio"]) else "cast",
                "stage": "waiting",
            })
    return rows
