"""Integrity checks for reviewed visual evidence; never generate approval."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

MANIFEST = "approval.json"
_SHA = re.compile(r"[0-9a-f]{64}")


def verify(baselines: Path, status: str, names) -> None:
    """Require a complete digest inventory once any baseline is committed.

    Pending review without evidence is allowed for patch development only.
    Approval metadata is an audit record, not authentication of the owner.
    """
    if status not in ("pending_review", "approved"):
        raise ValueError("invalid visual baseline review status")
    manifest = baselines / MANIFEST
    images = {p.name for p in baselines.glob("*.png")}
    if status == "pending_review":
        if manifest.exists() or images:
            raise ValueError("pending review must not contain approved baseline evidence")
        return
    required = {f"{name}.png" for name in names}
    if not required or images != required:
        raise ValueError("approved baseline scenario inventory mismatch")
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("missing regular baseline approval manifest")
    record = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("schema") != 1:
        raise ValueError("invalid baseline approval manifest schema")
    approval = record.get("owner_approval")
    if not isinstance(approval, str) or not approval.strip():
        raise ValueError("missing owner approval reference")
    candidate = record.get("candidate_sha")
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("invalid approved candidate SHA")
    digests = record.get("sha256")
    if not isinstance(digests, dict) or set(digests) != required:
        raise ValueError("approval manifest scenario inventory mismatch")
    for name in sorted(required):
        path = baselines / name
        digest = digests[name]
        if (path.is_symlink() or not path.is_file() or not isinstance(digest, str)
                or not _SHA.fullmatch(digest) or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError(f"approved baseline digest mismatch: {name}")
