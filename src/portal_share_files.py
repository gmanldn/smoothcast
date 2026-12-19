"""Resolve and revalidate the private storage backing one Smart Share entry."""
from __future__ import annotations

from pathlib import Path
import stat

import portal_upload_identity
import portal_upload_names
import portal_uploads


def verified(server, entry: dict) -> tuple[Path, str, int]:
    """Return one source only while its durable SHA identity still matches."""
    upload_id = entry.get("storage_upload_id") or entry.get("upload_id")
    try:
        result = server.uploads.verified_storage_file(upload_id)
    except portal_uploads.UploadError:
        if entry.get("peer_received") is not True or not isinstance(entry.get("verified_stat"), list):
            raise
        name, suffix, _audio = portal_upload_names._safe_name(entry.get("name"), allow_other=True)
        path = Path(server.uploads.root) / f"{upload_id}{suffix}"
        try:
            info = path.lstat()
            identity = portal_upload_identity._content_stat(path)
        except OSError as exc:
            raise portal_uploads.UploadError(404, "That shared file is no longer available.") from exc
        expected_stat = tuple(entry["verified_stat"])
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or identity != expected_stat or info.st_size != entry["size"]):
            raise portal_uploads.UploadError(
                409, "The shared source changed. Ask the sender to share it again.") from None
        return path, name, info.st_size
    path, name, size = result
    digest = entry.get("source_digest")
    if digest:
        cached = getattr(server.uploads, "_uploads", {}).get(upload_id)
        actual = getattr(cached, "media_digest", None)
        if actual and actual != digest:
            raise portal_uploads.UploadError(409, "The shared source changed. Ask the sender to share it again.")
    return path, name, size
